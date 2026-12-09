"""Where validated changes go. The agent itself never writes anywhere but its private copy; a sink does the delivery.

- LocalSink  : writes the validated files into AGENT_WORKSPACE (conflict check, backup, atomic replace)
- GithubSink : branch + one commit per file + pull request (never merges; GitHubClient has no merge or delete)
"""

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Protocol

from config import settings
from helpers.log import get_logger

from agent.github_api import GitHubClient
from agent.models import Delivery, DeliveryContext

logger = get_logger(__name__)


class Sink(Protocol):
    async def deliver(self, ctx: DeliveryContext) -> Delivery: ...


# ---- local ------------------------------------------------------------------------------------------------------


class LocalSink:
    def __init__(self, workspace: Path | None = None):
        self.ws = (workspace or settings.AGENT_WORKSPACE).resolve()

    async def deliver(self, ctx: DeliveryContext) -> Delivery:
        if not ctx.passed and not settings.AGENT_LOCAL_APPLY_UNVERIFIED:
            return Delivery(note="Validation failed, so nothing was written. The diff is in proposed_patch.")
        applied: list[str] = []
        skipped: list[str] = []
        backup = self.ws / ".agent_backups" / uuid.uuid4().hex[:8]
        for c in ctx.changes:
            reason = self._apply_one(c, backup)
            (skipped.append(f"{c.path} ({reason})") if reason else applied.append(c.path))
        note = f"Applied {len(applied)} file(s)."
        if applied and settings.AGENT_LOCAL_BACKUP:
            note += f" Backup of the originals: {backup}."
        if skipped:
            note += " Skipped: " + "; ".join(skipped) + "."
        if applied and not ctx.passed:
            note += " UNVERIFIED: validation did not pass."
        logger.info("local sink: %s", note)
        return Delivery(applied_files=applied, note=note)

    def _apply_one(self, c, backup: Path) -> str:
        """Write one file. Returns why it was skipped, or '' when it was applied."""
        target = (self.ws / c.path).resolve()
        if not target.is_relative_to(self.ws) or not target.is_file():
            return "path not valid"
        if target.read_bytes().decode("utf-8", "replace") != c.before:
            return "changed locally during the run"
        if settings.AGENT_LOCAL_BACKUP:
            dest = backup / c.path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, dest)
        tmp = target.with_name(target.name + ".agent.tmp")
        tmp.write_bytes(c.after.encode("utf-8"))
        shutil.copymode(target, tmp)
        os.replace(tmp, target)  # atomic: a reader never sees a half-written file
        return ""


# ---- github -----------------------------------------------------------------------------------------------------


def slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())[:5]
    return "-".join(words) or "change"


def build_pr_body(issue: str, diagnosis: str, plan: str, summary: str, report: str, files: list[str]) -> str:
    check = f"## Validation\n{report}\n\n" if report else ""
    return (
        f"## Request\n{issue}\n\n## Diagnosis\n{diagnosis}\n\n## Plan\n{plan}\n\n"
        f"## Changes made by the coder agent\n{summary}\n\n{check}"
        f"Files changed: {', '.join(f'`{f}`' for f in files)}\n\n"
        "---\n_Opened automatically by the agents. Review the diff and check the task is "
        "actually accomplished before merging._"
    )


class GithubSink:
    def __init__(self, gh: GitHubClient):
        self.gh = gh

    async def deliver(self, ctx: DeliveryContext) -> Delivery:
        if not ctx.passed and settings.AGENT_PR_ON_FAILED_VALIDATION != "draft":
            return Delivery(
                note="Validation failed, so nothing was pushed. The diff is in proposed_patch.",
                error="Validation failed after all coder tries; no branch or pull request was created.",
            )
        branch = f"{settings.AGENT_PR_BRANCH_PREFIX}{slug(ctx.issue)}-{uuid.uuid4().hex[:6]}"
        base = settings.AGENT_PR_BASE
        out = Delivery()
        try:
            await self.gh.create_branch(branch, base)
            out.branch = branch
            for c in ctx.changes:
                sha, _ = await self.gh.get_file(c.path, base)
                await self.gh.put_file(c.path, c.after, f"agent: update {c.path}", branch, sha)
            title = ctx.issue.strip().splitlines()[0][:70]
            body = build_pr_body(
                ctx.issue, ctx.diagnosis, ctx.plan, ctx.summary, ctx.report, [c.path for c in ctx.changes]
            )
            kwargs = {} if ctx.passed else {"draft": True}
            out.pr_url = await self.gh.create_pull_request(
                title=f"{'[agent]' if ctx.passed else '[agent][unverified]'} {title}",
                head=branch,
                base=base,
                body=body[:60_000],
                **kwargs,
            )
        except Exception as e:  # noqa: BLE001 - tell the user where the edits are
            logger.warning("github sink failed: %s", e)
            out.error = (
                f"Edits are on branch {out.branch} but publishing failed: {type(e).__name__}"
                if out.branch
                else f"Could not create the branch: {type(e).__name__}"
            )
        return out
