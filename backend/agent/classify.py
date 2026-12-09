"""Rule-based intent: is the request a question (answer only) or a change request? No LLM, no tokens."""

import re

QUESTION_MESSAGE = "Question only: no change was requested, so no plan was made and nothing was changed."

# Words that ask for a modification. Any of them makes the request a change request.
_CHANGE_WORDS = (
    "add|append|insert|create|make|change|modify|update|edit|fix|repair|correct|replace|rename|remove|delete|drop|"
    "set|increase|decrease|reduce|raise|lower|enable|disable|implement|write|refactor|rewrite|move|swap|switch|"
    "convert|upgrade|bump|patch|badal|badlo|jod|jodo|hata|hatao|bana|banao|sudhar|theek"
)
_CHANGE_RE = re.compile(rf"\b({_CHANGE_WORDS})\b", re.IGNORECASE)
PATH_RE = re.compile(r"[\w.\-]+/[\w.\-/]+|[\w\-]+\.[A-Za-z]\w{0,5}\b")


def classify_intent(issue: str) -> str:
    """'change' when the request asks for a modification, otherwise 'question' (the safe default: no change)."""
    return "change" if _CHANGE_RE.search(issue) else "question"
