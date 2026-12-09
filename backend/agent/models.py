from dataclasses import dataclass, field

from agent.changes import FileChange

ANALYST_SCHEMA = {
    "type": "object",
    "properties": {
        "diagnosis": {
            "type": "string",
            "description": "Root cause or, for a change request, where the change belongs. Evidence as file:line.",
        },
        "plan": {
            "type": "string",
            "description": "Numbered change list: exact repo-relative file path, location, edit. "
            "End with one line 'Acceptance: ...'.",
        },
        "files": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Exact repo-relative paths that must change (empty for a pure question).",
        },
    },
    "required": ["diagnosis", "plan", "files"],
    "additionalProperties": False,
}


class TargetUnavailable(RuntimeError):
    """The requested target cannot be used (not allowed, no token, folder missing)."""


@dataclass
class AgentOutput:
    """What one SDK call produced."""

    ok: bool
    text: str = ""
    structured: dict | None = None
    cost_usd: float = 0.0
    turns: int = 0
    error: str = ""
    fatal: bool = False  # the SDK raised (CLI died, bad API key, ...): the session cannot be reused


@dataclass
class DeliveryContext:
    issue: str
    changes: list[FileChange]
    diagnosis: str
    plan: str
    summary: str  # the coder's own summary
    report: str  # validation report (markdown), "" when validation is off
    passed: bool  # validation passed (or was off)


@dataclass
class Delivery:
    """What a sink did with the validated changes."""

    branch: str = ""  # github
    pr_url: str = ""  # github
    applied_files: list[str] = field(default_factory=list)  # local
    note: str = ""
    error: str = ""

    @property
    def delivered(self) -> bool:
        return bool(self.pr_url or self.branch or self.applied_files)


@dataclass
class RunResult:
    issue: str
    target: str = ""
    source: str = ""
    candidate_files: list[str] = field(default_factory=list)
    intent: str = ""
    trace: list[str] = field(default_factory=list)
    diagnosis: str = ""
    plan: str = ""
    proposed_patch: str = ""  # the coder's summary, or the diff when nothing was delivered
    branch: str = ""
    pr_url: str = ""
    applied_files: list[str] = field(default_factory=list)
    note: str = ""
    pr_error: str = ""
    validation: dict | None = None
    cost_usd: float = 0.0
    turns: int = 0
