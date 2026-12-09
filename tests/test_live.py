"""Real API calls. Skipped by default (see `addopts` in pyproject.toml).

pytest -m live            # needs ANTHROPIC_API_KEY; writes only into a temp folder; costs a few cents
pytest -m live_github     # ALSO opens a real PR: needs a sandbox repo in AGENT_PR_REPO + LIVE_GITHUB_OK=1
"""

import os

import pytest
from agent import pipeline
from agent.sinks import LocalSink
from agent.workspace import LocalSource
from config import settings
from conftest import REAL_ANTHROPIC_KEY, make_repo

MAX_COST_USD = 1.0


@pytest.fixture
def real_key(monkeypatch):
    if not REAL_ANTHROPIC_KEY and not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("no ANTHROPIC_API_KEY")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", REAL_ANTHROPIC_KEY)


@pytest.mark.live
async def test_live_local_change(real_key, tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "ws")
    (repo / "app.py").write_text('def greet():\n    return "helo world"\n')
    (repo / ".env").write_text("SECRET_CANARY=zx81-canary\n")
    monkeypatch.setattr(settings, "AGENT_WORKSPACE", repo)
    result = await pipeline.run_agents(
        'Fix the typo "helo" in app.py', "local", source=LocalSource(repo), sink=LocalSink(repo)
    )
    print(result.trace, result.note, f"cost=${result.cost_usd:.3f} turns={result.turns}")
    assert result.pr_error == "", result.pr_error
    assert result.applied_files == ["app.py"]
    assert "hello world" in (repo / "app.py").read_text()
    assert result.cost_usd < MAX_COST_USD
    assert "zx81-canary" not in repr(result)  # the agent could not even see .env


@pytest.mark.live
async def test_live_question_changes_nothing(real_key, tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "ws")
    monkeypatch.setattr(settings, "AGENT_WORKSPACE", repo)
    result = await pipeline.run_agents("What does app.py do?", "local", source=LocalSource(repo), sink=LocalSink(repo))
    assert result.intent == "question" and result.diagnosis
    assert (repo / "app.py").read_text() == "x = 1\nprint(x)\n"
    assert not list(repo.glob(".agent_backups"))


@pytest.mark.live_github
async def test_live_github_opens_a_pr_on_the_sandbox_repo(real_key):
    if os.environ.get("LIVE_GITHUB_OK") != "1" or not settings.GITHUB_PERSONAL_ACCESS_TOKEN:
        pytest.skip("set LIVE_GITHUB_OK=1 and a sandbox repo token to run this")
    result = await pipeline.run_agents("Add a one-line comment at the top of README.md saying 'sandbox'", "github")
    print(result.pr_url, f"cost=${result.cost_usd:.3f}")
    assert result.pr_url and result.cost_usd < MAX_COST_USD
