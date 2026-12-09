"""The analyst's read-only GitHub tools (an in-process MCP server)."""

import httpx
from agent import github_api, github_tools
from config import settings
from test_github_api import client


async def test_read_tools_return_compact_text_and_errors_as_text():
    commits = [
        {"sha": "f" * 40, "commit": {"message": "fix x", "author": {"name": "A", "date": "d"}}, "extra": "x" * 999}
    ]

    def handler(req: httpx.Request):
        if req.url.path.endswith("/commits"):
            return httpx.Response(200, json=commits)
        return httpx.Response(404, json={"message": "Not Found"})

    tools = {t.name: t for t in github_tools.build_tools(client(handler))}
    assert set(tools) == set(settings.GITHUB_READ_TOOLS)

    ok = await tools["list_commits"].handler({})
    text = ok["content"][0]["text"]
    assert "fix x" in text and "xxxx" not in text and "is_error" not in ok

    bad = await tools["get_issue"].handler({"number": 5})
    assert bad["is_error"] is True and bad["content"][0]["text"].startswith("Error:")


async def test_results_are_capped():
    big = [{"number": i, "title": "t" * 100, "state": "open", "html_url": "u", "body": "b" * 500} for i in range(20)]
    tools = {t.name: t for t in github_tools.build_tools(client(lambda req: httpx.Response(200, json=big)))}
    out = await tools["list_issues"].handler({"limit": 500})  # limit is clamped to 20 as well
    assert len(out["content"][0]["text"]) <= github_tools.MAX_RESULT_CHARS


def test_no_token_means_no_github_tools():
    assert github_tools.build_github_server() == ({}, [])


def test_server_is_filtered_by_the_allowed_tool_names(monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_PERSONAL_ACCESS_TOKEN", "t")
    monkeypatch.setattr(settings, "GITHUB_READ_TOOLS", ["list_commits", "get_issue"])
    servers, names = github_tools.build_github_server()
    assert names == ["mcp__gh__list_commits", "mcp__gh__get_issue"]
    assert list(servers) == ["gh"]
    monkeypatch.setattr(settings, "GITHUB_READ_TOOLS", [])
    assert github_tools.build_github_server() == ({}, [])


def test_the_client_has_no_merge_or_delete_methods():
    names = {n for n in dir(github_api.GitHubClient) if not n.startswith("_")}
    assert not {n for n in names if "merge" in n or "delete" in n}
