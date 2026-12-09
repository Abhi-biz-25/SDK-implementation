"""The safety net around the agent's tools, enforced in code (a PreToolUse hook), not by prompting.

Every Read / Grep / Glob / Edit call passes through `EditGuard.pre_tool_use` before it runs:
- the path must stay inside the run's private copy of the repository (symlinks and `..` are resolved first)
- secrets and tooling folders (.env*, .git, node_modules, ...) are off limits
- Glob patterns cannot be absolute or climb out with `..`
- Edit only touches files that already exist (an Edit with an empty old_string would otherwise create a file),
  only files the request or plan names, never `.claude/`, and at most AGENT_PR_MAX_FILES distinct files
"""

from dataclasses import dataclass, field
from pathlib import Path

from config import settings

DENIED_PARTS = {".git", ".venv", "venv", "node_modules", "__pycache__", "models", "vector_store", ".agent_backups"}


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


@dataclass
class EditGuard:
    root: Path
    allowed_context: str | None = None  # issue + plan text; None = the plan rule is off (analyst phase)
    max_files: int = settings.AGENT_PR_MAX_FILES
    touched: set[str] = field(default_factory=set)  # files the agent tried to edit (allowed attempts)
    denials: int = 0

    def resolve(self, raw: str) -> tuple[str | None, str | None]:
        """(repo-relative posix path, error). An empty path means "the repo root" (Grep/Glob default)."""
        if not raw:
            return "", None
        root = self.root.resolve()
        p = (root / raw).resolve()  # an absolute `raw` replaces `root`; the check below catches that
        if not p.is_relative_to(root):
            return None, "path is outside the repository"
        rel = p.relative_to(root)
        if DENIED_PARTS & set(rel.parts) or p.name.startswith(".env"):
            return None, "access to this path is not allowed"
        return rel.as_posix(), None

    async def pre_tool_use(self, input_data, tool_use_id, context) -> dict:
        tool = input_data.get("tool_name", "")
        args = input_data.get("tool_input") or {}

        pattern = str(args.get("pattern", "")) if tool == "Glob" else ""
        if pattern.startswith("/") or ".." in pattern.replace("\\", "/").split("/"):
            return self._block("glob pattern must stay inside the repository")

        rel, error = self.resolve(str(args.get("file_path") or args.get("path") or ""))
        if error:
            return self._block(error)

        if tool == "Edit":
            error = self._check_edit(rel or "")
            if error:
                return self._block(error)
            self.touched.add(rel or "")
        return {}

    def _check_edit(self, rel: str) -> str | None:
        if rel.startswith(".claude/"):
            return "files under .claude/ cannot be edited"
        if not (self.root / rel).is_file():
            return "only existing files can be edited; creating files is not allowed"
        ctx = self.allowed_context
        if ctx is not None and rel not in ctx and rel.rsplit("/", 1)[-1] not in ctx:
            return f"{rel} is not mentioned in the request or plan; only edit files the plan names"
        if rel not in self.touched and len(self.touched) >= self.max_files:
            return f"at most {self.max_files} files can be changed per run"
        return None

    def _block(self, reason: str) -> dict:
        self.denials += 1
        return _deny(reason)
