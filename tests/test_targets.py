"""Choosing and refusing targets (config default, per-request override, allow-list, missing prerequisites)."""

import pytest
from agent import endpoint, pipeline
from agent.github_api import GitHubClient
from agent.models import RunResult, TargetUnavailable
from agent.sinks import GithubSink, LocalSink
from agent.workspace import GithubSource, LocalSource
from config import settings
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_local_pair():
    source, sink = pipeline.make_pair("local")
    assert isinstance(source, LocalSource) and isinstance(sink, LocalSink)


def test_github_pair_needs_a_token():
    with pytest.raises(TargetUnavailable, match="GITHUB_PERSONAL_ACCESS_TOKEN"):
        pipeline.make_pair("github")  # there is no silent fallback to the local folder


def test_github_pair_with_a_token(monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_PERSONAL_ACCESS_TOKEN", "t")
    source, sink = pipeline.make_pair("github")
    assert isinstance(source, GithubSource) and isinstance(sink, GithubSink)
    assert isinstance(sink.gh, GitHubClient)


def test_github_pair_respects_pr_enabled(monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_PERSONAL_ACCESS_TOKEN", "t")
    monkeypatch.setattr(settings, "AGENT_PR_ENABLED", False)
    with pytest.raises(TargetUnavailable):
        pipeline.make_pair("github")


def test_target_outside_the_allow_list_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_ALLOWED_TARGETS", ["github"])
    with pytest.raises(TargetUnavailable, match="not allowed"):
        pipeline.make_pair("local")


async def test_run_agents_uses_the_config_default_when_no_target_is_given(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "AGENT_TARGET", "local")
    monkeypatch.setattr(settings, "AGENT_WORKSPACE", tmp_path / "missing")
    with pytest.raises(TargetUnavailable, match="not a folder"):
        await pipeline.run_agents("change something")  # LocalSource refuses a folder that does not exist


async def test_a_missing_local_folder_is_reported_not_swallowed(tmp_path):
    with pytest.raises(TargetUnavailable, match="not a folder"):
        await pipeline.run_agents("change x", "local", source=LocalSource(tmp_path / "nope"), sink=LocalSink(tmp_path))


class TestEndpoint:
    @pytest.fixture
    def client(self):
        app = FastAPI()
        app.include_router(endpoint.router)
        return TestClient(app)

    def test_request_target_is_passed_through(self, client, monkeypatch):
        seen = {}

        async def fake(issue, target=None):
            seen.update(issue=issue, target=target)
            return RunResult(issue=issue, target=target or "?", applied_files=["a.py"], note="Applied 1 file(s).")

        monkeypatch.setattr(endpoint, "run_agents", fake)
        body = client.post("/agents/run", json={"issue": "fix", "target": "local"}).json()
        assert seen == {"issue": "fix", "target": "local"}
        assert body["applied_files"] == ["a.py"] and body["note"] and body["target"] == "local"
        assert {"branch", "pr_url", "cost_usd", "turns", "validation", "trace"} <= body.keys()

    def test_target_defaults_to_none(self, client, monkeypatch):
        seen = {}

        async def fake(issue, target=None):
            seen["target"] = target
            return RunResult(issue=issue)

        monkeypatch.setattr(endpoint, "run_agents", fake)
        client.post("/agents/run", json={"issue": "fix"})
        assert seen["target"] is None

    def test_unknown_target_is_a_validation_error(self, client):
        assert client.post("/agents/run", json={"issue": "x", "target": "ftp"}).status_code == 422

    def test_unavailable_target_is_a_400(self, client, monkeypatch):
        async def fake(issue, target=None):
            raise TargetUnavailable("target 'local' is not allowed on this server")

        monkeypatch.setattr(endpoint, "run_agents", fake)
        resp = client.post("/agents/run", json={"issue": "x", "target": "local"})
        assert resp.status_code == 400 and "not allowed" in resp.json()["error"]
