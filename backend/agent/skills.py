"""Operator-chosen skills (skills/<name>/SKILL.md) for the analyst, the coder and the judge.

Two modes (AGENT_SKILLS_MODE):
- inject : the skill text is appended to the system prompt. Simple and predictable; best for a few short skills.
- native : the skill folder is copied to <run>/.claude/skills/ and Claude loads it on demand through the Skill
           tool (the SDK's `skills=[...]` option). Best for many or large skills.
The judge has no tools, so its skills are always injected.
Skills that need Bash, scripts or network cannot run here: the agent has no such tools.
"""

import shutil
from pathlib import Path

from config import settings


class SkillError(ValueError):
    pass


def _dir(name: str) -> Path:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise SkillError(f"invalid skill name: {name!r}")
    path = settings.AGENT_SKILLS_DIR / name
    if not (path / "SKILL.md").is_file():
        raise SkillError(f"skill '{name}' not found: expected {path / 'SKILL.md'}")
    return path


def _body(name: str) -> str:
    """SKILL.md without its YAML frontmatter."""
    text = (_dir(name) / "SKILL.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return text.strip()


def inject(names: list[str]) -> str:
    """Text to append to a system prompt ('' when there are no skills)."""
    return "".join(f"\n\n## Skill: {n}\n{_body(n)}" for n in names)


def install_native(run_dir: Path, names: list[str]) -> None:
    """Copy whole skill folders (SKILL.md plus its reference files) into the run's private copy."""
    for n in dict.fromkeys(names):
        shutil.copytree(_dir(n), run_dir / ".claude" / "skills" / n, dirs_exist_ok=True)


def judge_extra() -> str:
    return inject(settings.AGENT_JUDGE_SKILLS)


def all_agent_skills() -> list[str]:
    return list(dict.fromkeys([*settings.AGENT_ANALYST_SKILLS, *settings.AGENT_CODER_SKILLS]))
