"""The whole run, as plain Python (this replaces the LangGraph graph and the rule-based orchestrator).

    source.prepare -> private copy -> locator -> analyst -> (question? end) -> coder + validator loop -> sink

Local and github targets share every step but the first (source) and the last (sink).
"""

import asyncio
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from claude_agent_sdk import ClaudeSDKError
from config import settings
from helpers.log import get_logger

from agent import runner, skills, validator
from agent.changes import FileChange, collect_changes, unified_diff
from agent.classify import QUESTION_MESSAGE, classify_intent
from agent.github_api import get_client
from agent.github_tools import build_github_server
from agent.guard import EditGuard
from agent.models import DeliveryContext, RunResult, TargetUnavailable
from agent.retrieval import candidate_files, format_hits, search
from agent.sinks import GithubSink, LocalSink, Sink
from agent.workspace import GithubSource, LocalSource, Source, copy_baseline

logger = get_logger(__name__)

MAX_ATTEMPTS = 2  # analyst runs: the first try plus one retry
_slots = asyncio.Semaphore(settings.AGENT_MAX_CONCURRENT_RUNS)


def make_pair(target: str) -> tuple[Source, Sink]:
    """The source and sink for a target. Raises TargetUnavailable when it cannot be used."""
    if target not in settings.AGENT_ALLOWED_TARGETS:
        raise TargetUnavailable(f"target '{target}' is not allowed on this server")
    if target == "local":
        return LocalSource(), LocalSink()
    gh = get_client()
    if gh is None or not settings.AGENT_PR_ENABLED:
        raise TargetUnavailable("github target needs GITHUB_PERSONAL_ACCESS_TOKEN and AGENT_PR_ENABLED=true")
    return GithubSource(), GithubSink(gh)


async def run_agents(
    issue: str, target: str | None = None, *, source: Source | None = None, sink: Sink | None = None
) -> RunResult:
    """Run one request. `source`/`sink` can be injected (tests); otherwise they follow the target.

    Raises TargetUnavailable for a target that cannot be used; any other failure is reported in `pr_error`.
    """
    target = target or settings.AGENT_TARGET
    if source is None or sink is None:
        source, sink = make_pair(target)
    async with _slots:
        try:
            async with asyncio.timeout(settings.AGENT_RUN_TIMEOUT):
                return await _run(issue, target, source, sink)
        except TimeoutError:
            return RunResult(issue=issue, target=target, pr_error=f"Run timed out after {settings.AGENT_RUN_TIMEOUT}s.")
        except TargetUnavailable:
            raise
        except ClaudeSDKError as e:
            logger.exception("Claude SDK failed")
            return RunResult(issue=issue, target=target, pr_error=f"Agent runtime failed ({type(e).__name__}): {e}")


@dataclass
class _Ctx:
    """Everything the phases share."""

    r: RunResult
    baseline: Path
    run_dir: Path
    guard: EditGuard
    analysis: dict = field(default_factory=dict)
    changes: list[FileChange] = field(default_factory=list)
    passed: bool = True
    report: str = ""


async def _run(issue: str, target: str, source: Source, sink: Sink) -> RunResult:
    r = RunResult(issue=issue, target=target)
    baseline = await source.prepare()
    r.source = source.label
    with tempfile.TemporaryDirectory(prefix="agent-run-") as tmp:
        run_dir = Path(tmp) / "repo"
        await asyncio.to_thread(copy_baseline, baseline, run_dir)
        if settings.AGENT_SKILLS_MODE == "native":
            skills.install_native(run_dir, skills.all_agent_skills())
        c = _Ctx(r=r, baseline=baseline, run_dir=run_dir, guard=EditGuard(run_dir))

        candidates = await _locate(c, issue)
        r.intent = classify_intent(issue)
        r.trace.append(f"locator -> analyst (intent={r.intent})")

        if not await _analyse(c, issue, candidates):
            return r
        if r.intent == "question":
            r.trace.append("analyst -> end (question)")
            r.pr_error = QUESTION_MESSAGE
            return r

        await _code_and_validate(c, issue)
        if not c.changes:
            r.pr_error = r.pr_error or "No edits were made, so nothing was changed."
            return r
        await _deliver(c, sink, issue)
    return r


async def _locate(c: _Ctx, issue: str) -> str:
    """Rank the repository's chunks against the request (no LLM)."""
    hits = await asyncio.to_thread(
        search, c.run_dir, issue, settings.AGENT_CANDIDATE_CHUNKS, settings.AGENT_CANDIDATE_CHARS
    )
    c.r.candidate_files = candidate_files(hits)
    logger.info("locator: %d chunks from %s: %s", len(hits), c.r.source, c.r.candidate_files)
    return format_hits(hits)


def _add_cost(r: RunResult, out) -> None:
    r.cost_usd += out.cost_usd
    r.turns += out.turns


async def _analyse(c: _Ctx, issue: str, candidates: str) -> bool:
    """Phase A. Fills r.diagnosis / r.plan and c.analysis; False (with r.pr_error set) when it cannot."""
    r = c.r
    mcp, mcp_names = build_github_server()
    prompt = (
        f"Issue:\n{issue}\n\nCandidate code from the repository ({r.source}), ranked by relevance. "
        f"These are starting points; verify them with the tools:\n{candidates}"
    )
    for attempt in range(1, MAX_ATTEMPTS + 1):
        out = await runner.run_analyst(prompt, c.run_dir, c.guard, mcp, mcp_names)
        _add_cost(r, out)
        data = dict(out.structured or {})
        files = [f for f in data.get("files", []) if (c.run_dir / f).is_file()]
        if out.ok and data.get("diagnosis") and (r.intent == "question" or files):
            data["files"] = files
            c.analysis = data
            r.diagnosis, r.plan = data["diagnosis"], data.get("plan", "")
            return True
        reason = out.error or "the plan names no existing file"
        r.trace.append(f"analyst -> analyst (retry {attempt}: {reason})")
        prompt += "\n\nNote: your last answer was unusable. Name each file by its exact path from the repository root."
    r.pr_error = f"The analyst failed, so nothing was changed. Last error: {out.error or 'unusable answer'}"
    return False


async def _code_and_validate(c: _Ctx, issue: str) -> None:
    """Phase B: one coder session; a failed validation sends the model back to fix it, in the same session."""
    r = c.r
    c.guard.allowed_context = f"{issue}\n{r.plan}"
    planned = c.analysis.get("files", [])
    previous: dict | None = None
    prompt = f"Issue:\n{issue}\n\nPlan:\n{r.plan}"
    async with runner.CoderSession(c.run_dir, c.guard) as coder:
        for attempt in range(1, settings.AGENT_CODER_MAX_TRIES + 1):
            out = await coder.run(prompt)
            _add_cost(r, out)
            r.proposed_patch = out.text
            c.changes = collect_changes(c.baseline, c.run_dir, c.guard.touched)
            if not c.changes:
                r.trace.append(f"coder -> coder (no edit, try {attempt})")
                r.pr_error = out.error or f"The coder made no edit ({c.guard.denials} tool call(s) denied)."
                if out.fatal:
                    break
                prompt = (
                    f"Your previous attempt made no edit. {out.error or ''} "
                    "Read the file again and call Edit with text copied exactly from it."
                )
                continue
            r.pr_error = ""
            if not settings.AGENT_VALIDATION_ENABLED:
                break
            r.validation = await validator.check(c.changes, issue, r.plan, planned, previous)
            r.trace.append(f"validator -> passed={r.validation['passed']} (coder try {attempt})")
            if r.validation["passed"] or out.fatal:  # a dead session cannot rework
                break
            previous = r.validation
            prompt = (
                "Validation failed. Your earlier edits are already in the files: read them with Read and fix only "
                f"this: {r.validation['missing'] or 'unknown'}"
            )
        if r.validation is not None:
            c.passed = bool(r.validation["passed"])
            c.report = validator.format_report(r.validation, attempt, settings.AGENT_CODER_MAX_TRIES)


async def _deliver(c: _Ctx, sink: Sink, issue: str) -> None:
    """Phase C: hand the validated changes to the sink (local write or pull request)."""
    r = c.r
    ctx = DeliveryContext(
        issue=issue,
        changes=c.changes,
        diagnosis=r.diagnosis,
        plan=r.plan,
        summary=r.proposed_patch,
        report=c.report,
        passed=c.passed,
    )
    d = await sink.deliver(ctx)
    r.branch, r.pr_url, r.applied_files, r.note, r.pr_error = d.branch, d.pr_url, d.applied_files, d.note, d.error
    if not d.delivered:  # nothing left the sandbox: give the caller the diff instead
        r.proposed_patch = unified_diff(c.changes)
    r.trace.append(f"sink -> done (delivered={d.delivered})")
