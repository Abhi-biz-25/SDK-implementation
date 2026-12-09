"""Shared fixtures. Nothing here calls the Anthropic API or GitHub: the SDK, the judge and GitHub are faked.

The pipeline tests take the `target` fixture, so every one of them runs twice: once for the local target and once
for the github target. Only the delivery assertions differ.
"""

import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from agent import pipeline, runner, validator
from agent.changes import FileChange
from agent.models import AgentOutput
from agent.sinks import GithubSink, LocalSink
from agent.workspace import LocalSource
from config import settings

APP = "x = 1\nprint(x)\n"
REAL_ANTHROPIC_KEY = settings.ANTHROPIC_API_KEY  # read before the tests blank it; only the live tests use it


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path):
    """Whatever the developer has in .env, the tests use fake credentials and a fake repo."""
    monkeypatch.setattr(settings, "AGENT_PR_REPO", "acme/demo")
    monkeypatch.setattr(settings, "AGENT_PR_BASE", "main")
    monkeypatch.setattr(settings, "GITHUB_PERSONAL_ACCESS_TOKEN", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "AGENT_SKILLS_MODE", "inject")
    monkeypatch.setattr(settings, "AGENT_ANALYST_SKILLS", [])
    monkeypatch.setattr(settings, "AGENT_CODER_SKILLS", [])
    monkeypatch.setattr(settings, "AGENT_JUDGE_SKILLS", [])
    monkeypatch.setattr(settings, "AGENT_SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr(settings, "AGENT_VALIDATION_ENABLED", True)
    monkeypatch.setattr(settings, "AGENT_CODER_MAX_TRIES", 3)
    monkeypatch.setattr(settings, "AGENT_ALLOWED_TARGETS", ["local", "github"])
    monkeypatch.setattr(settings, "AGENT_LOCAL_APPLY_UNVERIFIED", False)
    monkeypatch.setattr(settings, "AGENT_LOCAL_BACKUP", True)
    monkeypatch.setattr(settings, "AGENT_PR_ON_FAILED_VALIDATION", "draft")


# ---- a fake GitHub ----------------------------------------------------------------------------------------------


class FakeGitHub:
    """Same methods as GitHubClient, kept in memory. `fail_on` names a method that should raise."""

    def __init__(self, files: dict[str, str]):
        self.base_files = dict(files)
        self.branches: dict[str, dict[str, str]] = {}
        self.calls: list[tuple] = []
        self.pull_requests: list[dict] = []
        self.fail_on: str | None = None

    def _maybe_fail(self, name: str) -> None:
        if self.fail_on == name:
            raise RuntimeError(f"{name} failed")

    async def create_branch(self, branch, from_branch):
        self.calls.append(("create_branch", branch, from_branch))
        self._maybe_fail("create_branch")
        self.branches[branch] = dict(self.base_files)

    async def get_file(self, path, ref):
        self.calls.append(("get_file", path, ref))
        files = self.base_files if ref == "main" else self.branches[ref]
        return f"sha-{path}", files[path]

    async def put_file(self, path, content, message, branch, sha):
        self.calls.append(("put_file", path, branch, sha))
        self._maybe_fail("put_file")
        self.branches[branch][path] = content

    async def create_pull_request(self, title, head, base, body, draft=False):
        self.calls.append(("create_pull_request", head))
        self._maybe_fail("create_pull_request")
        self.pull_requests.append({"title": title, "head": head, "base": base, "body": body, "draft": draft})
        return f"https://github.com/acme/demo/pull/{len(self.pull_requests)}"


# ---- a fake Claude SDK ------------------------------------------------------------------------------------------


@dataclass
class CoderStep:
    """What one coder.run() does: edits are (path, old, new) and go through the real EditGuard."""

    edits: list[tuple[str, str, str]] = field(default_factory=list)
    text: str = "DONE: edited"


@dataclass
class FakeSDK:
    analyst: list[AgentOutput] = field(default_factory=list)
    coder: list[CoderStep] = field(default_factory=list)
    analyst_prompts: list[str] = field(default_factory=list)
    coder_prompts: list[str] = field(default_factory=list)
    sessions: int = 0
    denied: list[str] = field(default_factory=list)


def analysis(files, diagnosis="found the cause", plan=None):
    plan = plan if plan is not None else f"1. edit {files[0] if files else 'nothing'}\nAcceptance: x is 2"
    return AgentOutput(
        ok=True, structured={"diagnosis": diagnosis, "plan": plan, "files": files}, cost_usd=0.05, turns=3
    )


@pytest.fixture
def sdk(monkeypatch):
    fake = FakeSDK()

    async def run_analyst(prompt, run_dir, guard, mcp=None, mcp_names=None):
        fake.analyst_prompts.append(prompt)
        return fake.analyst.pop(0)

    class FakeCoder:
        def __init__(self, run_dir, guard):
            fake.sessions += 1
            self.run_dir, self.guard = Path(run_dir), guard

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def run(self, prompt):
            fake.coder_prompts.append(prompt)
            step = fake.coder.pop(0)
            for path, old, new in step.edits:
                hook_input = {"tool_name": "Edit", "tool_input": {"file_path": str(self.run_dir / path)}}
                denial = await self.guard.pre_tool_use(hook_input, None, None)
                if denial:
                    fake.denied.append(denial["hookSpecificOutput"]["permissionDecisionReason"])
                    continue
                f = self.run_dir / path
                f.write_text(f.read_text().replace(old, new))
            return AgentOutput(ok=True, text=step.text, cost_usd=0.1, turns=2)

    monkeypatch.setattr(runner, "run_analyst", run_analyst)
    monkeypatch.setattr(runner, "CoderSession", FakeCoder)
    return fake


@pytest.fixture
def judge(monkeypatch):
    """Scripted judge: `replies` are consumed in order (the last one repeats); `diffs` collects what it was shown."""
    state = {"replies": ["VERDICT: RESOLVED\nMISSING: nothing"], "diffs": [], "calls": 0}

    async def fake_judge(issue, plan, diff):
        state["diffs"].append(diff)
        reply = state["replies"][min(state["calls"], len(state["replies"]) - 1)]
        state["calls"] += 1
        if isinstance(reply, Exception):
            raise reply
        return validator.parse_verdict(reply)

    monkeypatch.setattr(validator, "_judge", fake_judge)
    return state


# ---- the repository and the two targets -------------------------------------------------------------------------


def make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.py").write_text(APP)
    (root / "README.md").write_text("# demo\n")
    (root / ".env").write_text("SECRET=1\n")
    (root / "node_modules").mkdir(exist_ok=True)
    (root / "node_modules" / "dep.js").write_text("module.exports = 1\n")
    return root


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "workspace")


class FakeGithubSource:
    """Stands in for GithubSource: serves a fixed snapshot folder."""

    def __init__(self, path: Path):
        self.path, self.label = path, "github:acme/demo@abc1234"

    async def prepare(self):
        return self.path


@dataclass
class Env:
    target: str
    repo: Path  # local: the workspace; github: the snapshot (the baseline)
    source: object
    sink: object
    gh: FakeGitHub | None = None

    async def run(self, issue: str):
        return await pipeline.run_agents(issue, self.target, source=self.source, sink=self.sink)

    def baseline_text(self, name="app.py") -> str:
        return (self.repo / name).read_text()


@pytest.fixture(params=["local", "github"])
def target(request):
    return request.param


@pytest.fixture
def env(target, repo, tmp_path, monkeypatch) -> Env:
    if target == "local":
        monkeypatch.setattr(settings, "AGENT_WORKSPACE", repo)
        return Env("local", repo, LocalSource(repo), LocalSink(repo))
    snapshot = tmp_path / "snapshot"
    shutil.copytree(repo, snapshot, ignore=shutil.ignore_patterns(".env", "node_modules"))
    gh = FakeGitHub({"app.py": APP, "README.md": "# demo\n"})
    return Env("github", snapshot, FakeGithubSource(snapshot), GithubSink(gh), gh)


def change(path="app.py", before=APP, after=APP.replace("x = 1", "x = 2")) -> FileChange:
    return FileChange(path, before, after)
