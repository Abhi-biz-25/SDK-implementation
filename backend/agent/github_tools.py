"""Read-only GitHub tools (history, issues, pull requests) for the analyst, as an in-process MCP server.

Nothing here can write: GitHubClient has no merge/delete methods, and the model gets no write tool at all.
"""

import json

from claude_agent_sdk import create_sdk_mcp_server, tool
from config import settings

from agent.github_api import GitHubClient, GitHubError, get_client

SERVER_NAME = "gh"
MAX_RESULT_CHARS = 4000


def _text(s: str, error: bool = False) -> dict:
    out: dict = {"content": [{"type": "text", "text": s[:MAX_RESULT_CHARS]}]}
    if error:
        out["is_error"] = True
    return out


async def _call(make) -> dict:
    try:
        return _text(json.dumps(await make(), indent=1, default=str))
    except GitHubError as e:
        return _text(f"Error: {e}", error=True)


def _compact(item: dict, keys: tuple[str, ...]) -> dict:
    return {k: item.get(k) for k in keys if k in item}


def _commit(c: dict) -> dict:
    info = c.get("commit", {})
    return {
        "sha": c.get("sha", "")[:10],
        "message": info.get("message", "")[:200],
        "author": info.get("author", {}).get("name"),
        "date": info.get("author", {}).get("date"),
    }


def _issue(i: dict) -> dict:
    return {**_compact(i, ("number", "title", "state", "html_url")), "body": (i.get("body") or "")[:500]}


def _limit(args: dict, default: int = 10) -> int:
    return max(1, min(int(args.get("limit", default)), 20))


def build_tools(gh: GitHubClient) -> list:
    """All read-only tools, before the GITHUB_READ_TOOLS filter."""
    limit_schema = {"type": "object", "properties": {"limit": {"type": "integer"}}}
    state_schema = {
        "type": "object",
        "properties": {"state": {"type": "string", "enum": ["open", "closed", "all"]}, "limit": {"type": "integer"}},
    }
    number_schema = {"type": "object", "properties": {"number": {"type": "integer"}}, "required": ["number"]}

    @tool(
        "list_commits",
        "List recent commits on the main branch, optionally only those touching `path`.",
        {"type": "object", "properties": {"path": {"type": "string"}, **limit_schema["properties"]}},
    )
    async def list_commits(args):
        return await _call(lambda: _map(gh.list_commits(args.get("path", ""), _limit(args)), _commit))

    @tool(
        "get_commit",
        "Show one commit: its message and the files it changed.",
        {"type": "object", "properties": {"sha": {"type": "string"}}, "required": ["sha"]},
    )
    async def get_commit(args):
        async def run():
            c = await gh.get_commit(str(args["sha"]))
            files = [_compact(f, ("filename", "status", "additions", "deletions")) for f in c.get("files", [])[:30]]
            return {**_commit(c), "files": files}

        return await _call(run)

    @tool("list_issues", "List issues of the repository (state: open, closed or all).", state_schema)
    async def list_issues(args):
        return await _call(lambda: _map(gh.list_issues(args.get("state", "open"), _limit(args)), _issue))

    @tool("get_issue", "Show one issue by number.", number_schema)
    async def get_issue(args):
        return await _call(lambda: _one(gh.get_issue(int(args["number"])), _issue))

    @tool("list_pull_requests", "List pull requests of the repository (state: open, closed or all).", state_schema)
    async def list_pull_requests(args):
        return await _call(lambda: _map(gh.list_pull_requests(args.get("state", "open"), _limit(args)), _issue))

    @tool("get_pull_request", "Show one pull request by number.", number_schema)
    async def get_pull_request(args):
        return await _call(lambda: _one(gh.get_pull_request(int(args["number"])), _issue))

    return [list_commits, get_commit, list_issues, get_issue, list_pull_requests, get_pull_request]


async def _map(awaitable, fn) -> list:
    return [fn(x) for x in await awaitable]


async def _one(awaitable, fn) -> dict:
    return fn(await awaitable)


def build_github_server() -> tuple[dict, list[str]]:
    """(mcp_servers, allowed tool names), or ({}, []) when no token is configured."""
    gh = get_client()
    if gh is None:
        return {}, []
    tools = [t for t in build_tools(gh) if t.name in settings.GITHUB_READ_TOOLS]
    if not tools:
        return {}, []
    server = create_sdk_mcp_server(name=SERVER_NAME, version="1.0.0", tools=tools)
    return {SERVER_NAME: server}, [f"mcp__{SERVER_NAME}__{t.name}" for t in tools]
