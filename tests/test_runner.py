"""How runner.py configures the SDK (no API call is made: only the options and message mapping are checked)."""

import pytest
from agent import runner
from agent.guard import EditGuard
from claude_agent_sdk import CLINotFoundError, ResultMessage
from claude_agent_sdk._errors import ResultError
from config import settings


def result(subtype="success", is_error=False, **kw):
    base = dict(subtype=subtype, duration_ms=1, duration_api_ms=1, is_error=is_error, num_turns=4, session_id="s")
    return ResultMessage(**{**base, **kw})


def test_a_clean_success_maps_to_ok():
    out = runner.to_output(result(result="DONE: ok", total_cost_usd=0.12, structured_output={"a": 1}))
    assert out.ok and out.text == "DONE: ok" and out.cost_usd == 0.12 and out.turns == 4 and out.structured == {"a": 1}


@pytest.mark.parametrize("subtype", ["error_max_turns", "error_max_budget_usd", "error_during_execution"])
def test_error_subtypes_are_not_ok_and_carry_the_reason(subtype):
    out = runner.to_output(result(subtype=subtype, is_error=True, errors=["too many turns"]))
    assert not out.ok and out.error.startswith(subtype) and "too many turns" in out.error and out.text == ""


def test_a_successful_result_flagged_as_error_is_not_ok_and_keeps_the_reason():  # API failure, refusal, ...
    out = runner.to_output(result(is_error=True, result="Invalid API key"))
    assert not out.ok and out.error == "success: Invalid API key" and out.text == ""


def opts(tmp_path, tools, **kw):
    guard = EditGuard(tmp_path)
    return runner.build_options(
        system="sys",
        run_dir=tmp_path,
        tools=tools,
        guard=guard,
        budget=1.5,
        skill_names=kw.pop("skill_names", []),
        **kw,
    )


def test_the_analyst_is_read_only_and_fails_closed(tmp_path):
    o = opts(tmp_path, runner.READ_TOOLS)
    assert o.tools == ["Read", "Grep", "Glob"] and "Edit" not in o.allowed_tools
    assert o.permission_mode == "dontAsk"  # anything not allowed is denied
    assert o.setting_sources == []  # no CLAUDE.md / settings of any kind
    assert o.max_budget_usd == 1.5 and o.model == "claude-sonnet-5-5" and o.cwd == tmp_path
    (matcher,) = o.hooks["PreToolUse"]
    assert matcher.on_failure == "block" and matcher.matcher == "Read|Grep|Glob|Edit"
    assert not {"Bash", "Write", "WebFetch", "WebSearch", "NotebookEdit"} & set(o.tools)


def test_the_coder_gets_edit_but_nothing_else_dangerous(tmp_path):
    o = opts(tmp_path, runner.EDIT_TOOLS)
    assert o.tools == ["Read", "Grep", "Glob", "Edit"]
    assert not {"Bash", "Write", "WebFetch", "NotebookEdit"} & set(o.tools)


def test_the_api_key_from_dotenv_is_handed_to_the_sdk_explicitly(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-test")
    assert opts(tmp_path, runner.READ_TOOLS).env == {"ANTHROPIC_API_KEY": "sk-test"}
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    assert opts(tmp_path, runner.READ_TOOLS).env == {}  # nothing empty is passed (it would shadow a real key)


def test_mcp_tools_are_allowed_by_name_and_schema_is_forwarded(tmp_path):
    o = opts(
        tmp_path, runner.READ_TOOLS, mcp={"gh": object()}, mcp_names=["mcp__gh__get_issue"], schema={"type": "object"}
    )
    assert "mcp__gh__get_issue" in o.allowed_tools and "mcp__gh__get_issue" not in o.tools
    assert o.output_format == {"type": "json_schema", "schema": {"type": "object"}}


def test_inject_mode_appends_skill_text_and_does_not_enable_the_skill_tool(tmp_path, monkeypatch):
    (settings.AGENT_SKILLS_DIR / "s1").mkdir(parents=True)
    (settings.AGENT_SKILLS_DIR / "s1" / "SKILL.md").write_text("---\nname: s1\n---\nBe careful.\n")
    o = opts(tmp_path, runner.EDIT_TOOLS, skill_names=["s1"])
    assert o.system_prompt.startswith("sys") and "## Skill: s1\nBe careful." in o.system_prompt
    assert "Skill" not in o.tools and o.skills is None and o.setting_sources == []


def test_native_mode_enables_exactly_the_chosen_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SKILLS_MODE", "native")
    o = opts(tmp_path, runner.EDIT_TOOLS, skill_names=["s1", "s2"])
    assert o.skills == ["s1", "s2"] and "Skill" in o.tools
    assert o.system_prompt == "sys"  # nothing injected
    assert o.setting_sources is None  # left to the SDK, which loads project settings for the skills


def test_native_mode_without_skills_stays_isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SKILLS_MODE", "native")
    o = opts(tmp_path, runner.READ_TOOLS, skill_names=[])
    assert o.skills is None and o.setting_sources == [] and "Skill" not in o.tools


def test_effort_is_only_set_when_configured(tmp_path, monkeypatch):
    assert opts(tmp_path, runner.READ_TOOLS).effort is None
    monkeypatch.setattr(settings, "AGENT_EFFORT", "medium")
    assert opts(tmp_path, runner.READ_TOOLS).effort == "medium"


# ---- collect(): the SDK raises ResultError AFTER yielding the error result ---------------------------------------


async def stream(*items):
    for item in items:
        if isinstance(item, Exception):
            raise item
        yield item


async def test_collect_keeps_the_result_message_when_the_sdk_raises_afterwards():
    failed = result(subtype="error_max_turns", is_error=True, total_cost_usd=0.4, errors=["max turns"])
    out = await runner.collect(
        stream(failed, ResultError("Claude Code returned an error result", data={}, exit_code=1))
    )
    assert not out.ok and out.cost_usd == 0.4 and out.error.startswith("error_max_turns") and out.fatal


async def test_collect_without_a_result_message_uses_the_exception():
    err = ResultError("Claude Code returned an error result: Invalid API key", data={"subtype": "success"}, exit_code=1)
    out = await runner.collect(stream(err))
    assert not out.ok and out.fatal and "Invalid API key" in out.error and out.error.startswith("success")


async def test_collect_turns_any_sdk_error_into_a_fatal_output():
    out = await runner.collect(stream(CLINotFoundError("claude not found")))
    assert not out.ok and out.fatal and out.error.startswith("CLINotFoundError")


async def test_collect_passes_a_normal_stream_through():
    out = await runner.collect(stream(result(result="DONE", total_cost_usd=0.1)))
    assert out.ok and out.text == "DONE" and not out.fatal
    out = await runner.collect(stream())
    assert not out.ok and out.error == runner.NO_RESULT
