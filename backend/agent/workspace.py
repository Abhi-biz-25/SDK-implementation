"""Where the agent's code comes from (the source) and the private copy it works in.

The agent never edits the baseline. Both targets copy the baseline into a per-run folder first:
- local  : baseline = AGENT_WORKSPACE (the developer's own folder)
- github : baseline = a snapshot of AGENT_PR_REPO@AGENT_PR_BASE, cached by commit SHA
"""

import shutil
from pathlib import Path
from typing import Protocol

from config import settings

from agent.models import TargetUnavailable
from agent.repo_snapshot import prepare_workspace

# Never copied: secrets, VCS data, dependency folders, caches and the agent's own backups.
SKIP = shutil.ignore_patterns(
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "models",
    "vector_store",
    ".agent_cache",
    ".agent_backups",
    ".pytest_cache",
    ".ruff_cache",
    ".env",
    ".env.*",
)


class Source(Protocol):
    label: str

    async def prepare(self) -> Path:
        """The baseline folder ("before" state). Treated as read-only."""
        ...


class LocalSource:
    label = "local checkout"

    def __init__(self, workspace: Path | None = None):
        self.workspace = (workspace or settings.AGENT_WORKSPACE).resolve()

    async def prepare(self) -> Path:
        if not self.workspace.is_dir():
            raise TargetUnavailable(f"local target: AGENT_WORKSPACE {self.workspace} is not a folder")
        return self.workspace


class GithubSource:
    def __init__(self) -> None:
        self.label = ""

    async def prepare(self) -> Path:
        try:
            path, self.label = await prepare_workspace(allow_local_fallback=False)
        except RuntimeError as e:
            raise TargetUnavailable(str(e)) from e
        return path


def copy_baseline(baseline: Path, run_dir: Path) -> None:
    """Real copy (no hardlinks: the agent may write in place and must never touch the baseline).

    The target repo's own `.claude/` (settings can define hooks) and CLAUDE.md are untrusted input for a server, so
    they are removed. Skills the operator chose are installed afterwards (see skills.py).
    """
    shutil.copytree(baseline, run_dir, ignore=SKIP, symlinks=False)
    shutil.rmtree(run_dir / ".claude", ignore_errors=True)
    (run_dir / "CLAUDE.md").unlink(missing_ok=True)
