"""Validator: checks the coder's edits before anything is delivered (a local write or a pull request).

Two layers, cheapest first:
1. Plain-code checks (no LLM): every file the analyst named was edited, and every edited file is still well formed.
2. An LLM judge that sees the request, the plan and the real diff (not the coder's own summary) and says whether the
   request is resolved. It is a different call from the coder's, so the coder cannot just confirm its own work.

The result goes to the pipeline: pass -> deliver, fail -> the coder reworks (up to AGENT_CODER_MAX_TRIES).
"""

import ast
import json
import re
from pathlib import Path

import tomllib
from anthropic import AsyncAnthropic
from config import settings
from helpers.log import get_logger

from agent import skills
from agent.changes import FileChange, signature, unified_diff
from agent.classify import PATH_RE
from agent.prompts import JUDGE_PROMPT

logger = get_logger(__name__)

_VERDICT_RE = re.compile(r"VERDICT:\s*(NOT[_ ]RESOLVED|RESOLVED)", re.IGNORECASE)
_MISSING_RE = re.compile(r"MISSING:\s*(.+)", re.IGNORECASE | re.DOTALL)
_SQL_NOISE_RE = re.compile(r"/\*.*?\*/|--[^\n]*|'(?:[^']|'')*'|\"[^\"]*\"", re.DOTALL)


def syntax_problem(path: str, text: str) -> str | None:
    """A short description of why `text` is not a well-formed `path`, or None when it looks fine (or is unknown)."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    try:
        if ext == "py":
            ast.parse(text)
        elif ext == "json":
            json.loads(text)
        elif ext == "toml":
            tomllib.loads(text)
        elif ext == "sql":
            code = _SQL_NOISE_RE.sub("", text)
            if code.count("(") != code.count(")"):
                return "unbalanced parentheses"
    except (SyntaxError, ValueError) as e:  # json/toml errors are ValueErrors
        return f"{type(e).__name__}: {e}"[:200]
    return None


def planned_files(plan: str, root: Path) -> list[str]:
    """Paths a plan text names that really exist under `root` (guessed names are ignored)."""
    found: list[str] = []
    for match in PATH_RE.findall(plan):
        path = match.strip(".,;:()[]`'\"")
        if path not in found and (root / path).is_file():
            found.append(path)
    return found


def parse_verdict(reply: str) -> tuple[bool | None, str]:
    """(resolved?, what is missing) from the judge's reply; (None, ...) when the reply is not understandable."""
    m = _VERDICT_RE.search(reply)
    if not m:
        return None, ""
    missing = _MISSING_RE.search(reply)
    text = missing.group(1).strip() if missing else ""
    return m.group(1).upper().replace(" ", "_") == "RESOLVED", text


_client: AsyncAnthropic | None = None


def _judge_client() -> AsyncAnthropic:
    global _client
    if _client is None:
        _client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY or None)
    return _client


async def _judge(issue: str, plan: str, diff: str) -> tuple[bool | None, str]:
    """Ask the judge model. (None, "") when it refuses or its reply cannot be understood."""
    user = f"Request:\n{issue}\n\nPlan:\n{plan}\n\nDiff of the changes:\n{diff or '(no changes)'}"
    logger.info("judge skills (inject): %s", settings.AGENT_JUDGE_SKILLS or "none")
    resp = await _judge_client().beta.messages.create(
        model=settings.AGENT_JUDGE_MODEL,
        max_tokens=4000,  # adaptive-thinking tokens count against this too
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # if the model declines, the API retries on a fallback model
        system=JUDGE_PROMPT + skills.judge_extra(),
        messages=[{"role": "user", "content": user}],
    )
    if resp.stop_reason == "refusal":
        return None, ""
    return parse_verdict(next((b.text for b in resp.content if b.type == "text"), ""))


async def check(
    changes: list[FileChange], issue: str, plan: str, planned: list[str], previous: dict | None = None
) -> dict:
    """Run every check on the coder's changes and return the validation result.

    `planned` is the analyst's file list. `previous` is the validation of the coder's last try on a rework. Two
    rules depend on it:
    - a rework that made no new edit cannot have fixed anything, so it fails with the same missing list;
    - a judge that could not answer cannot clear a failure the earlier validation found.
    """
    sig = signature(changes)
    was_failing = bool(previous) and not previous.get("passed")
    no_new_edit = was_failing and previous.get("signature") == sig
    edited = [c.path for c in changes]
    checks: list[dict] = []
    missing: list[str] = []

    wanted = [p for p in planned if p not in edited]
    checks.append(
        {
            "name": "Plan coverage",
            "ok": not wanted,
            "detail": f"not edited yet: {', '.join(wanted)}" if wanted else "every file named in the plan was edited",
        }
    )
    if wanted:
        missing.append(f"The plan names {', '.join(wanted)} but they were not edited.")

    for c in changes:
        problem = syntax_problem(c.path, c.after)
        detail = problem or "no syntax problem"
        checks.append({"name": f"Well formed: {c.path}", "ok": problem is None, "detail": detail})
        if problem:
            missing.append(f"{c.path} is broken after the edit ({problem}).")

    if no_new_edit:  # nothing changed since the last failure: asking the judge again would only cost tokens
        still = previous.get("missing") or "the problems found by the last validation"
        checks.append({"name": "Rework made an edit", "ok": False, "detail": "no new edit since the last validation"})
        missing.append(f"You made no new edit, so nothing changed. Still missing: {still}")
        return _result(checks, missing, "not run", sig)

    judge = "unavailable"
    try:
        resolved, why = await _judge(issue, plan, unified_diff(changes))
    except Exception as e:  # noqa: BLE001 - a judge outage must not look like a failed fix
        logger.warning("validator judge failed: %s", type(e).__name__)
        resolved, why = None, ""
    if resolved is True:
        judge = "resolved"
    elif resolved is False:
        judge = "not resolved"
        missing.append(why or "The judge says the request is not resolved.")
    if resolved is None and was_failing:  # cannot clear an earlier failure without a verdict
        detail = "the judge could not answer, so the earlier failure is not cleared"
        missing.append(f"Not verified (the judge could not answer). Earlier validation said: {previous.get('missing')}")
    else:
        detail = {
            "resolved": "resolved",
            "not resolved": why,
            "unavailable": "did not run (no verdict): this request was NOT independently checked",
        }[judge]
    checks.append(
        {
            "name": "Judge (does the diff resolve the request?)",
            "ok": resolved is True or (resolved is None and not was_failing),
            "detail": detail,
        }
    )
    return _result(checks, missing, judge, sig)


def _result(checks: list[dict], missing: list[str], judge: str, sig: str) -> dict:
    return {
        "passed": all(c["ok"] for c in checks),
        "checks": checks,
        "missing": " ".join(missing),
        "judge": judge,
        "signature": sig,
    }


def format_report(validation: dict, attempt: int, max_tries: int) -> str:
    """Markdown for the PR body or the local note."""
    status = "PASSED" if validation["passed"] else "NOT VERIFIED: the checks below still fail"
    rows = [f"- [{'x' if c['ok'] else ' '}] **{c['name']}**: {c['detail']}" for c in validation["checks"]]
    note = ""
    if validation["passed"] and validation.get("judge") == "unavailable":
        note = (
            "\n\n> The LLM judge did not run, so only the plain-code checks above were done. Review the diff carefully."
        )
    return f"Result: **{status}** (coder try {attempt} of {max_tries})\n" + "\n".join(rows) + note
