"""GithubSink: branch -> one commit per file -> pull request. Never merges."""

from agent.models import DeliveryContext
from agent.sinks import GithubSink, slug
from config import settings
from conftest import APP, FakeGitHub, change


def make(passed=True, changes=None):
    gh = FakeGitHub({"app.py": APP, "README.md": "# demo\n"})
    ctx = DeliveryContext("Fix the thing\nmore detail", changes or [change()], "diag", "plan", "DONE", "report", passed)
    return gh, ctx


async def test_branch_is_created_before_any_commit_and_the_pr_comes_last():
    gh, ctx = make(changes=[change(), change("README.md", "# demo\n", "# demo!\n")])
    d = await GithubSink(gh).deliver(ctx)
    names = [c[0] for c in gh.calls]
    assert names.index("create_branch") < names.index("put_file")
    assert names[-1] == "create_pull_request"
    assert [c for c in gh.calls if c[0] == "put_file"] == [
        ("put_file", "app.py", d.branch, "sha-app.py"),  # the blob sha comes from the base branch
        ("put_file", "README.md", d.branch, "sha-README.md"),
    ]
    assert d.pr_url.endswith("/pull/1") and d.branch.startswith("agent/fix-the-thing-")


async def test_pr_title_body_and_draft_flag():
    gh, ctx = make()
    await GithubSink(gh).deliver(ctx)
    pr = gh.pull_requests[0]
    assert pr["title"] == "[agent] Fix the thing"  # first line of the request only
    assert pr["draft"] is False and pr["base"] == "main"
    assert "## Validation\nreport" in pr["body"] and "`app.py`" in pr["body"]


async def test_unverified_work_becomes_a_draft_pr():
    gh, ctx = make(passed=False)
    await GithubSink(gh).deliver(ctx)
    assert gh.pull_requests[0]["draft"] is True
    assert gh.pull_requests[0]["title"].startswith("[agent][unverified]")


async def test_none_policy_pushes_nothing_when_validation_failed():
    settings.AGENT_PR_ON_FAILED_VALIDATION = "none"
    gh, ctx = make(passed=False)
    d = await GithubSink(gh).deliver(ctx)
    assert gh.calls == [] and not d.delivered and d.error


async def test_failure_after_the_branch_exists_names_the_branch():
    gh, ctx = make()
    gh.fail_on = "put_file"
    d = await GithubSink(gh).deliver(ctx)
    assert d.branch and d.branch in d.error and "publishing failed" in d.error
    assert d.pr_url == ""


async def test_failure_creating_the_branch():
    gh, ctx = make()
    gh.fail_on = "create_branch"
    d = await GithubSink(gh).deliver(ctx)
    assert d.branch == "" and "Could not create the branch" in d.error


def test_slug():
    assert slug("Fix the Login bug, now!") == "fix-the-login-bug-now"
    assert slug("!!!") == "change"
