"""The agent's edits, measured on disk (what really changed), not what the model says it changed."""

import difflib
import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class FileChange:
    path: str  # repo-relative, posix
    before: str
    after: str


def collect_changes(baseline: Path, run_dir: Path, touched: set[str]) -> list[FileChange]:
    """Compare every file the agent tried to edit with its baseline copy; keep the ones that really differ.

    Files are decoded from bytes so CRLF line endings survive. A file that is not valid UTF-8 is skipped (it is
    never pushed or written back).
    """
    out: list[FileChange] = []
    for rel in sorted(touched):
        try:
            before = (baseline / rel).read_bytes().decode("utf-8")
            after = (run_dir / rel).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if before != after:
            out.append(FileChange(rel, before, after))
    return out


def unified_diff(changes: list[FileChange], max_chars: int = 12_000) -> str:
    parts = [
        "\n".join(
            difflib.unified_diff(
                c.before.splitlines(), c.after.splitlines(), f"a/{c.path}", f"b/{c.path}", n=2, lineterm=""
            )
        )
        for c in changes
    ]
    text = "\n".join(parts)
    return text if len(text) <= max_chars else text[:max_chars] + "\n...[diff truncated]"


def signature(changes: list[FileChange]) -> str:
    """A fingerprint of the current edits: lets the validator tell whether a rework changed anything."""
    h = hashlib.sha256()
    for c in changes:
        h.update(c.path.encode() + b"\0" + c.after.encode() + b"\0")
    return h.hexdigest()
