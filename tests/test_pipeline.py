"""The whole run for both targets (every test here runs with target=local and target=github)."""

import pytest
from agent.classify import QUESTION_MESSAGE
from agent.models import AgentOutput
from config import settings
from conftest import APP, CoderStep, analysis

EDIT = CoderStep(edits=[("app.py", "x = 1", "x = 2")])
NOT_RESOLVED = "VERDICT: NOT_RESOLVED\nMISSING: print() still shows the old value"
RESOLVED = "VERDICT: RESOLVED\nMISSING: nothing"


async def test_question_ends_after_the_analyst(env, sdk, judge):
    sdk.analyst = [analysis([])]
    result = await env.run("what does app.py do?")
    assert result.intent == "question"
    assert result.pr_error == QUESTION_MESSAGE
    assert result.diagnosis == "found the cause"
    assert sdk.sessions == 0
    assert not (result.branch or result.pr_url or result.applied_files)
    assert env.baseline_text() == APP


async def test_happy_path_delivers_to_the_target(env, sdk, judge):
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    result = await env.run("change x to 2 in app.py")

    assert result.target == env.target
    assert result.validation["passed"] is True
    assert result.pr_error == ""
    assert result.cost_usd == pytest.approx(0.15)
    assert result.turns == 5
    assert "analyst" in result.trace[0] or "locator" in result.trace[0]
    if env.target == "local":
        assert result.applied_files == ["app.py"]
        assert "Applied 1 file(s)" in result.note
        assert env.baseline_text() == "x = 2\nprint(x)\n"
        assert (list(env.repo.glob(".agent_backups/*/app.py")) or [None])[0].read_text() == APP
        assert not result.branch and not result.pr_url
    else:
        assert result.pr_url.endswith("/pull/1")
        assert result.branch.startswith("agent/change-x-to-2-in-")
        pr = env.gh.pull_requests[0]
        assert pr["draft"] is False and pr["title"].startswith("[agent] ")
        assert env.gh.branches[result.branch]["app.py"] == "x = 2\nprint(x)\n"
        assert "Result: **PASSED**" in pr["body"]
        assert not result.applied_files
    assert "x = 2" in judge["diffs"][0] and "-x = 1" in judge["diffs"][0]  # the judge saw the real diff


async def test_the_baseline_is_never_edited_by_the_agent(env, sdk, judge):
    """The agent works in a private copy; for github that includes the snapshot cache."""
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    judge["replies"] = [NOT_RESOLVED]
    settings.AGENT_CODER_MAX_TRIES = 1
    await env.run("change x to 2 in app.py")
    assert env.baseline_text() == APP


async def test_analyst_retries_once_then_succeeds(env, sdk, judge):
    sdk.analyst = [AgentOutput(ok=False, error="error_max_turns"), analysis(["app.py"])]
    sdk.coder = [EDIT]
    result = await env.run("change x to 2 in app.py")
    assert len(sdk.analyst_prompts) == 2
    assert any("retry 1" in t and "error_max_turns" in t for t in result.trace)
    assert result.validation["passed"]


async def test_analyst_failing_twice_stops_the_run(env, sdk, judge):
    sdk.analyst = [AgentOutput(ok=False, error="boom"), AgentOutput(ok=False, error="boom")]
    result = await env.run("change x to 2 in app.py")
    assert "analyst failed" in result.pr_error
    assert sdk.sessions == 0


async def test_a_plan_naming_no_existing_file_is_retried(env, sdk, judge):
    sdk.analyst = [analysis(["does/not/exist.py"]), analysis(["app.py"])]
    sdk.coder = [EDIT]
    result = await env.run("change x to 2 in app.py")
    assert len(sdk.analyst_prompts) == 2
    assert "exact path" in sdk.analyst_prompts[1]
    assert result.validation["passed"]


async def test_coder_without_edit_is_asked_again_in_the_same_session(env, sdk, judge):
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [CoderStep(text="DONE: nothing to do"), EDIT]
    result = await env.run("change x to 2 in app.py")
    assert sdk.sessions == 1
    assert "no edit" in sdk.coder_prompts[1]
    assert result.validation["passed"]


async def test_coder_that_never_edits_ends_with_an_error(env, sdk, judge):
    settings.AGENT_CODER_MAX_TRIES = 2
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [CoderStep(), CoderStep()]
    result = await env.run("change x to 2 in app.py")
    assert "no edit" in result.pr_error.lower()
    assert not (result.branch or result.pr_url or result.applied_files)


async def test_failed_validation_reworks_in_the_same_session_then_passes(env, sdk, judge):
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT, CoderStep(edits=[("app.py", "print(x)", "print(x + 0)")])]
    judge["replies"] = [NOT_RESOLVED, RESOLVED]
    result = await env.run("change x to 2 in app.py")
    assert sdk.sessions == 1  # one SDK session: context and edits survive the rework
    assert "print() still shows the old value" in sdk.coder_prompts[1]
    assert result.validation["passed"]
    assert any("passed=False" in t for t in result.trace) and any("passed=True" in t for t in result.trace)
    assert result.applied_files == ["app.py"] if env.target == "local" else result.pr_url


async def test_rework_without_a_new_edit_fails_without_calling_the_judge_again(env, sdk, judge):
    settings.AGENT_CODER_MAX_TRIES = 2
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT, CoderStep()]  # the rework changes nothing
    judge["replies"] = [NOT_RESOLVED]
    result = await env.run("change x to 2 in app.py")
    assert judge["calls"] == 1
    assert "no new edit" in result.validation["missing"]


async def test_validation_exhausted(env, sdk, judge):
    settings.AGENT_CODER_MAX_TRIES = 2
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT, CoderStep(edits=[("app.py", "print(x)", "print(x * 1)")])]
    judge["replies"] = [NOT_RESOLVED]
    result = await env.run("change x to 2 in app.py")
    assert result.validation["passed"] is False
    if env.target == "local":
        assert env.baseline_text() == APP  # nothing written
        assert not result.applied_files
        assert "Validation failed" in result.note
        assert "+x = 2" in result.proposed_patch  # the diff is handed back instead
    else:
        pr = env.gh.pull_requests[0]  # default policy: a draft PR marked unverified
        assert pr["draft"] is True and pr["title"].startswith("[agent][unverified]")
        assert "NOT VERIFIED" in pr["body"]


async def test_validation_exhausted_github_none_policy_pushes_nothing(env, sdk, judge):
    if env.target != "github":
        pytest.skip("github-only policy")
    settings.AGENT_PR_ON_FAILED_VALIDATION = "none"
    settings.AGENT_CODER_MAX_TRIES = 1
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    judge["replies"] = [NOT_RESOLVED]
    result = await env.run("change x to 2 in app.py")
    assert env.gh.calls == []  # no branch, no commit, no PR
    assert "no branch or pull request" in result.pr_error
    assert "+x = 2" in result.proposed_patch


async def test_local_apply_unverified_option(env, sdk, judge):
    if env.target != "local":
        pytest.skip("local-only option")
    settings.AGENT_LOCAL_APPLY_UNVERIFIED = True
    settings.AGENT_CODER_MAX_TRIES = 1
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    judge["replies"] = [NOT_RESOLVED]
    result = await env.run("change x to 2 in app.py")
    assert result.applied_files == ["app.py"]
    assert "UNVERIFIED" in result.note
    assert env.baseline_text() == "x = 2\nprint(x)\n"


async def test_the_guard_stops_edits_to_files_the_plan_does_not_name(env, sdk, judge):
    settings.AGENT_CODER_MAX_TRIES = 1
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [CoderStep(edits=[("README.md", "# demo", "# hacked")])]
    result = await env.run("change x to 2 in app.py")
    assert any("not mentioned" in d for d in sdk.denied)
    assert (env.repo / "README.md").read_text() == "# demo\n"
    assert not (result.branch or result.applied_files)


async def test_validation_can_be_switched_off(env, sdk, judge, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_VALIDATION_ENABLED", False)
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    result = await env.run("change x to 2 in app.py")
    assert judge["calls"] == 0
    assert result.validation is None
    assert result.applied_files == ["app.py"] if env.target == "local" else result.pr_url


async def test_the_run_leaves_no_temp_folder_behind(env, sdk, judge, tmp_path):
    import tempfile
    from pathlib import Path

    before = set(Path(tempfile.gettempdir()).glob("agent-run-*"))
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    await env.run("change x to 2 in app.py")
    assert set(Path(tempfile.gettempdir()).glob("agent-run-*")) == before


async def test_the_analyst_error_reason_reaches_the_caller(env, sdk, judge):
    sdk.analyst = [AgentOutput(ok=False, error="success: Invalid API key", fatal=True)] * 2
    result = await env.run("change x to 2 in app.py")
    assert "Invalid API key" in result.pr_error


async def test_a_dead_coder_session_still_validates_and_delivers_what_it_edited(env, sdk, judge):
    """The CLI died after the first edit (fatal): no rework is possible, but the edit is still checked."""
    sdk.analyst = [analysis(["app.py"])]
    sdk.coder = [EDIT]
    original = sdk.coder
    judge["replies"] = [NOT_RESOLVED]

    import agent.runner as runner_module

    session_cls = runner_module.CoderSession

    class Dying(session_cls):
        async def run(self, prompt):
            out = await super().run(prompt)
            out.fatal = True
            return out

    runner_module.CoderSession = Dying
    try:
        result = await env.run("change x to 2 in app.py")
    finally:
        runner_module.CoderSession = session_cls
    assert original == [] and sdk.sessions == 1 and len(sdk.coder_prompts) == 1  # no second try on a dead session
    assert result.validation["passed"] is False
