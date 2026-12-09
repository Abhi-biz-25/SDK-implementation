"""The validator: plain-code checks, the judge's verdict handling, and the judge call itself."""

import pytest
from agent import skills, validator
from agent.validator import check, format_report, parse_verdict, planned_files, syntax_problem
from config import settings
from conftest import APP, change

RESOLVED = "VERDICT: RESOLVED\nMISSING: nothing"
NOT_RESOLVED = "VERDICT: NOT_RESOLVED\nMISSING: the LIMIT is missing"


# ---- pure helpers -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,text,bad",
    [
        ("a.py", "x = (1\n", True),
        ("a.py", "x = 1\n", False),
        ("a.json", '{"a": }', True),
        ("a.json", '{"a": 1}', False),
        ("a.toml", "a = = 1", True),
        ("q.sql", "select (1", True),
        ("q.sql", "select (1)  -- ( ignored in comments", False),
        ("README.md", "anything ( goes", False),
        ("noext", "(", False),
    ],
)
def test_syntax_problem(path, text, bad):
    assert (syntax_problem(path, text) is not None) is bad


def test_parse_verdict():
    assert parse_verdict(RESOLVED) == (True, "nothing")
    assert parse_verdict("VERDICT: NOT RESOLVED\nMISSING: no limit") == (False, "no limit")
    assert parse_verdict("I think it looks fine") == (None, "")


def test_planned_files_ignores_guessed_names(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("a = 1\n")
    plan = "1. edit `pkg/a.py`, then pkg/ghost.py and also a.py (wrong)"
    assert planned_files(plan, tmp_path) == ["pkg/a.py"]


# ---- check() ----------------------------------------------------------------------------------------------------


async def test_passes_when_everything_is_fine(judge):
    result = await check([change()], "issue", "plan", ["app.py"])
    assert result["passed"] and result["judge"] == "resolved" and result["missing"] == ""
    assert [c["ok"] for c in result["checks"]] == [True, True, True]
    assert result["signature"]


async def test_plan_coverage_fails_when_a_planned_file_was_not_edited(judge):
    result = await check([change()], "issue", "plan", ["app.py", "other.py"])
    assert not result["passed"] and "other.py" in result["missing"]


async def test_a_syntax_error_in_the_edit_fails(judge):
    result = await check([change(after="x = (1\n")], "issue", "plan", ["app.py"])
    assert not result["passed"] and "app.py is broken" in result["missing"]


async def test_the_judge_says_not_resolved(judge):
    judge["replies"] = [NOT_RESOLVED]
    result = await check([change()], "issue", "plan", ["app.py"])
    assert not result["passed"] and result["judge"] == "not resolved" and "LIMIT is missing" in result["missing"]


async def test_an_unavailable_judge_does_not_fail_a_first_try(judge):
    judge["replies"] = [RuntimeError("API down")]
    result = await check([change()], "issue", "plan", ["app.py"])
    assert result["passed"] and result["judge"] == "unavailable"
    assert "NOT independently checked" in result["checks"][-1]["detail"]
    assert "judge did not run" in format_report(result, 1, 3)


async def test_an_unavailable_judge_cannot_clear_an_earlier_failure(judge):
    judge["replies"] = [NOT_RESOLVED]
    first = await check([change()], "issue", "plan", ["app.py"])
    judge["replies"] = [RuntimeError("API down")]
    second = await check([change(after="x = 3\n")], "issue", "plan", ["app.py"], first)
    assert not second["passed"] and "could not answer" in second["missing"]


async def test_a_rework_with_the_same_edits_fails_without_asking_the_judge(judge):
    judge["replies"] = [NOT_RESOLVED]
    first = await check([change()], "issue", "plan", ["app.py"])
    calls = judge["calls"]
    second = await check([change()], "issue", "plan", ["app.py"], first)
    assert judge["calls"] == calls and second["judge"] == "not run"
    assert "no new edit" in second["missing"] and "LIMIT is missing" in second["missing"]


async def test_the_judge_is_shown_the_real_diff(judge):
    await check([change()], "issue", "plan", ["app.py"])
    assert "-x = 1" in judge["diffs"][0] and "+x = 2" in judge["diffs"][0]


def test_report_formats_pass_and_fail():
    passed = {"passed": True, "judge": "resolved", "checks": [{"name": "A", "ok": True, "detail": "d"}]}
    assert "Result: **PASSED** (coder try 1 of 3)" in format_report(passed, 1, 3)
    failed = {"passed": False, "judge": "x", "checks": [{"name": "A", "ok": False, "detail": "bad"}]}
    assert "NOT VERIFIED" in format_report(failed, 3, 3) and "- [ ] **A**: bad" in format_report(failed, 3, 3)


# ---- the judge call ---------------------------------------------------------------------------------------------


class FakeMessages:
    def __init__(self, reply):
        self.reply, self.kwargs = reply, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return self.reply


class Reply:
    def __init__(self, text="", stop_reason="end_turn"):
        self.stop_reason = stop_reason
        self.content = [type("B", (), {"type": "text", "text": text})()] if text else []


@pytest.fixture
def judge_api(monkeypatch):
    holder = {}

    def install(reply):
        messages = FakeMessages(reply)
        beta = type("Beta", (), {"messages": messages})()
        monkeypatch.setattr(validator, "_judge_client", lambda: type("C", (), {"beta": beta})())
        holder["messages"] = messages
        return messages

    return install


async def test_judge_call_uses_the_configured_model_and_a_fallback(judge_api):
    messages = judge_api(Reply(RESOLVED))
    assert await validator._judge("issue", "plan", "diff text") == (True, "nothing")
    kw = messages.kwargs
    assert kw["model"] == settings.AGENT_JUDGE_MODEL == "claude-sonnet-5-5"
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert "diff text" in kw["messages"][0]["content"] and "temperature" not in kw


async def test_a_refusal_means_no_verdict(judge_api):
    judge_api(Reply(stop_reason="refusal"))
    assert await validator._judge("i", "p", "d") == (None, "")


async def test_judge_skills_are_injected_into_the_prompt(judge_api, monkeypatch, tmp_path):
    (settings.AGENT_SKILLS_DIR / "checklist").mkdir(parents=True)
    (settings.AGENT_SKILLS_DIR / "checklist" / "SKILL.md").write_text(
        "---\nname: checklist\n---\nAlways check tests.\n"
    )
    monkeypatch.setattr(settings, "AGENT_JUDGE_SKILLS", ["checklist"])
    messages = judge_api(Reply(RESOLVED))
    await validator._judge("i", "p", "d")
    assert "## Skill: checklist\nAlways check tests." in messages.kwargs["system"]
    assert "name: checklist" not in messages.kwargs["system"]  # the frontmatter is dropped
    assert skills.judge_extra().startswith("\n\n## Skill: checklist")


def test_apps_baseline_constant_is_what_the_tests_assume():
    assert APP == "x = 1\nprint(x)\n"
