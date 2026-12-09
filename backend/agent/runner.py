"""The only module that talks to the Claude Agent SDK: one analyst call and one coder session.

Tools are restricted twice: `tools=` is the set the model can see at all, `allowed_tools=` auto-approves them, and
`permission_mode="dontAsk"` denies everything else. A PreToolUse hook (guard.py) checks every call's paths.
"""

from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    HookMatcher,
    ResultMessage,
    ToolUseBlock,
    query,
)
from claude_agent_sdk._errors import ResultError
from config import settings
from helpers.log import get_logger

from agent import skills
from agent.guard import EditGuard
from agent.models import ANALYST_SCHEMA, AgentOutput
from agent.prompts import ANALYST_PROMPT, CODER_PROMPT

logger = get_logger(__name__)

READ_TOOLS = ["Read", "Grep", "Glob"]
EDIT_TOOLS = [*READ_TOOLS, "Edit"]


def _env() -> dict[str, str]:
    """The key comes from .env through our settings; pydantic does not export it to os.environ, so pass it on."""
    return {"ANTHROPIC_API_KEY": settings.ANTHROPIC_API_KEY} if settings.ANTHROPIC_API_KEY else {}


def to_output(msg: ResultMessage) -> AgentOutput:
    """Map the SDK's final message to our AgentOutput (ok only for a clean success)."""
    ok = msg.subtype == "success" and not msg.is_error
    # An API failure (bad key, overloaded, ...) arrives as subtype "success" + is_error with the prose in `result`.
    detail = "; ".join(getattr(msg, "errors", None) or []) or (msg.result or "")
    return AgentOutput(
        ok=ok,
        text=(msg.result or "") if ok else "",
        structured=getattr(msg, "structured_output", None),
        cost_usd=msg.total_cost_usd or 0.0,
        turns=msg.num_turns,
        error="" if ok else f"{msg.subtype}: {detail}".rstrip(": ")[:400],
    )


def build_options(
    *,
    system: str,
    run_dir: Path,
    tools: list[str],
    guard: EditGuard,
    budget: float,
    skill_names: list[str],
    mcp: dict | None = None,
    mcp_names: list[str] | None = None,
    schema: dict | None = None,
) -> ClaudeAgentOptions:
    native = settings.AGENT_SKILLS_MODE == "native" and bool(skill_names)
    logger.info("skills (%s mode): %s", settings.AGENT_SKILLS_MODE, skill_names or "none")
    if settings.AGENT_SKILLS_MODE == "inject":
        system += skills.inject(skill_names)
    kwargs: dict = {}
    if native:
        kwargs["skills"] = skill_names  # the SDK enables the Skill tool and project settings itself
        tools = [*tools, "Skill"]
    else:
        kwargs["setting_sources"] = []  # no CLAUDE.md / settings of any kind
    if settings.AGENT_EFFORT:
        kwargs["effort"] = settings.AGENT_EFFORT
    if schema:
        kwargs["output_format"] = {"type": "json_schema", "schema": schema}
    return ClaudeAgentOptions(
        system_prompt=system,
        cwd=run_dir,
        tools=tools,
        allowed_tools=[*tools, *(mcp_names or [])],
        mcp_servers=mcp or {},
        permission_mode="dontAsk",
        model=settings.AGENT_MODEL,
        max_turns=settings.AGENT_MAX_STEPS,
        max_budget_usd=budget,
        env=_env(),
        hooks={
            "PreToolUse": [HookMatcher(matcher="Read|Grep|Glob|Edit", hooks=[guard.pre_tool_use], on_failure="block")]
        },
        **kwargs,
    )


def _log_tools(msg: AssistantMessage) -> None:
    for block in msg.content:
        if isinstance(block, ToolUseBlock):
            logger.info("tool call: %s %s", block.name, str(block.input)[:200])


NO_RESULT = "the SDK returned no result message"


async def collect(stream) -> AgentOutput:
    """Drain an SDK message stream into one AgentOutput. Never raises an SDK error.

    After an error result (max turns, API failure, bad key, ...) the SDK first yields the ResultMessage and then
    raises ResultError. Catching it here keeps what the run already produced (cost, reason) instead of losing it.
    """
    out = AgentOutput(ok=False, error=NO_RESULT)
    try:
        async for msg in stream:  # no `break`: it can break asyncio cleanup
            if isinstance(msg, AssistantMessage):
                _log_tools(msg)
            elif isinstance(msg, ResultMessage):
                out = to_output(msg)
    except ResultError as e:
        if out.error == NO_RESULT:
            out = AgentOutput(ok=False, error=f"{e.subtype or 'error'}: {e}"[:400])
        out.fatal = True
    except ClaudeSDKError as e:
        out = AgentOutput(ok=False, error=f"{type(e).__name__}: {e}"[:400], cost_usd=out.cost_usd, fatal=True)
    return out


async def run_analyst(
    prompt: str, run_dir: Path, guard: EditGuard, mcp: dict | None = None, mcp_names: list[str] | None = None
) -> AgentOutput:
    """One read-only call that returns {diagnosis, plan, files} as structured output."""
    options = build_options(
        system=ANALYST_PROMPT,
        run_dir=run_dir,
        tools=READ_TOOLS,
        guard=guard,
        budget=settings.AGENT_ANALYST_BUDGET_USD,
        skill_names=settings.AGENT_ANALYST_SKILLS,
        mcp=mcp,
        mcp_names=mcp_names,
        schema=ANALYST_SCHEMA,
    )
    return await collect(query(prompt=prompt, options=options))


class CoderSession:
    """One SDK session for the whole coder phase: on a rework the model keeps its context and its edits stay on disk."""

    def __init__(self, run_dir: Path, guard: EditGuard):
        options = build_options(
            system=CODER_PROMPT,
            run_dir=run_dir,
            tools=EDIT_TOOLS,
            guard=guard,
            budget=settings.AGENT_CODER_BUDGET_USD,
            skill_names=settings.AGENT_CODER_SKILLS,
        )
        self._client = ClaudeSDKClient(options)

    async def __aenter__(self) -> "CoderSession":
        await self._client.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.disconnect()

    async def run(self, prompt: str) -> AgentOutput:
        try:
            await self._client.query(prompt)
        except ClaudeSDKError as e:  # e.g. the CLI process already died
            return AgentOutput(ok=False, error=f"{type(e).__name__}: {e}"[:400], fatal=True)
        return await collect(self._client.receive_response())
