"""EditGuard: the code-level safety net around every tool call (same behaviour for both targets)."""

import pytest
from agent.guard import EditGuard


@pytest.fixture
def run(tmp_path):
    root = tmp_path / "run"
    (root / "pkg").mkdir(parents=True)
    (root / "app.py").write_text("x = 1\n")
    (root / "pkg" / "a.py").write_text("a = 1\n")
    (root / "pkg" / "b.py").write_text("b = 1\n")
    (root / "c.py").write_text("c = 1\n")
    (root / ".claude" / "skills").mkdir(parents=True)
    (root / ".claude" / "skills" / "s.md").write_text("skill")
    (tmp_path / "secret.txt").write_text("outside")
    return root


def guard(root, context=None, max_files=5):
    return EditGuard(root, allowed_context=context, max_files=max_files)


async def call(g, tool, **args):
    return await g.pre_tool_use({"tool_name": tool, "tool_input": args}, "id", None)


def denied(result) -> str:
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"
    return result["hookSpecificOutput"]["permissionDecisionReason"]


async def test_allows_reads_inside_the_repo(run):
    g = guard(run)
    assert await call(g, "Read", file_path=str(run / "app.py")) == {}
    assert await call(g, "Read", file_path="pkg/a.py") == {}
    assert await call(g, "Grep", pattern="x", path="pkg") == {}
    assert await call(g, "Grep", pattern="x") == {}  # no path = the repo root
    assert await call(g, "Glob", pattern="**/*.py") == {}
    assert g.denials == 0


@pytest.mark.parametrize("path", ["../secret.txt", "pkg/../../secret.txt", "/etc/passwd"])
async def test_paths_outside_the_repo_are_denied(run, path):
    g = guard(run)
    assert "outside the repository" in denied(await call(g, "Read", file_path=path))
    assert g.denials == 1


async def test_a_symlink_that_points_outside_is_denied(run, tmp_path):
    (run / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert "outside the repository" in denied(await call(guard(run), "Read", file_path="link.txt"))


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        ".env.production",
        "pkg/.env",
        ".git/config",
        "node_modules/x/y.js",
        ".agent_backups/1/app.py",
    ],
)
async def test_secrets_and_tooling_folders_are_denied(run, path):
    assert "not allowed" in denied(await call(guard(run), "Read", file_path=path))
    assert "not allowed" in denied(await call(guard(run), "Grep", pattern="k", path=path))


@pytest.mark.parametrize("pattern", ["/etc/*", "../**/*", "a/../../b", "..\\x"])
async def test_glob_patterns_cannot_escape(run, pattern):
    assert "glob pattern" in denied(await call(guard(run), "Glob", pattern=pattern))


async def test_edit_needs_an_existing_file(run):
    g = guard(run)
    assert "only existing files" in denied(await call(g, "Edit", file_path="new.py", old_string="", new_string="x"))
    assert g.touched == set()


async def test_edit_never_touches_dot_claude(run):
    assert ".claude" in denied(await call(guard(run), "Edit", file_path=".claude/skills/s.md"))
    assert await call(guard(run), "Read", file_path=".claude/skills/s.md") == {}  # skills stay readable


async def test_edit_only_files_the_plan_names(run):
    g = guard(run, context="Fix app.py\n1. edit pkg/a.py")
    assert await call(g, "Edit", file_path=str(run / "app.py")) == {}
    assert await call(g, "Edit", file_path="pkg/a.py") == {}
    assert "not mentioned" in denied(await call(g, "Edit", file_path="c.py"))
    assert g.touched == {"app.py", "pkg/a.py"}


async def test_the_plan_rule_is_off_without_a_context(run):
    assert await call(guard(run, context=None), "Edit", file_path="c.py") == {}


async def test_at_most_max_files_distinct_files(run):
    g = guard(run, max_files=2)
    assert await call(g, "Edit", file_path="app.py") == {}
    assert await call(g, "Edit", file_path="app.py") == {}  # the same file again is fine
    assert await call(g, "Edit", file_path="c.py") == {}
    assert "at most 2 files" in denied(await call(g, "Edit", file_path="pkg/a.py"))
    assert g.touched == {"app.py", "c.py"}
