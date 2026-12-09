# Architecture

```
POST /agents/run  {issue, target?}
        |
   AGENT_TARGET  ----- local  --> LocalSource  (baseline = AGENT_WORKSPACE)
   (or request)  \---- github --> GithubSource (baseline = snapshot of AGENT_PR_REPO@AGENT_PR_BASE, cached by SHA)
        |
   private copy of the baseline in a temp folder (no .env*, .git, node_modules, ...; deleted after the run)
        |
   Locator      ranks the repo's code chunks against the request (BM25, no LLM)
   Analyst      Claude, read-only (Read/Grep/Glob + GitHub read tools) -> {diagnosis, plan, files}
        |            question? -> the diagnosis is the answer, END
   Coder        Claude, ONE SDK session, Edit tool only, every call checked by EditGuard
   Validator    code checks (plan coverage, syntax) + LLM judge on the real diff
        |            fails -> back to the same coder session with what is missing (max AGENT_CODER_MAX_TRIES)
   Sink  ---- LocalSink  : conflict check, backup, atomic write into AGENT_WORKSPACE  -> applied_files + note
         \--- GithubSink : branch, one commit per file, pull request (never merges)   -> branch + pr_url
```

| Module (`backend/agent/`) | Role |
|---|---|
| `pipeline.py` | the whole run as plain Python (replaces LangGraph + the rule-based orchestrator) |
| `runner.py` | the only module that imports the Claude Agent SDK; builds options, drains streams, never raises SDK errors |
| `guard.py` | PreToolUse hook: path, secrets, plan and file-count rules |
| `workspace.py` | `LocalSource`, `GithubSource`, `copy_baseline` |
| `sinks.py` | `LocalSink`, `GithubSink` |
| `changes.py` | edits measured on disk: `collect_changes`, `unified_diff`, `signature` |
| `validator.py` | checks + judge (Anthropic Messages API, `claude-sonnet-5-5`) |
| `skills.py` | operator skills, `inject` or `native` |
| `github_tools.py` | read-only GitHub tools as an in-process MCP server |
| `github_api.py`, `retrieval.py`, `repo_snapshot.py` | unchanged from the LangGraph version (snapshot gained `allow_local_fallback`) |

Why one coder session: on a rework the model keeps its context and its earlier edits are already on disk, so the old
`read_branch_file` tool and the "edit_count" bookkeeping are gone.

Why the agent works in a copy: both targets validate before delivering, so a failed run never leaves a half-written
local folder or an empty branch on GitHub, and the snapshot cache can never be corrupted by an in-place write.
