# Claude SDK Agents

FastAPI service. A plain-language request becomes a code change, delivered either **into a local folder** or as a
**GitHub Pull Request** that a human reviews and merges. Built on the Claude Agent SDK (Claude Sonnet 5.5 by default).
It replaces the LangGraph version in `../langraph-agents`.

Flow: locator (BM25 code search, no LLM) -> analyst (read-only) -> coder (Edit tool) -> validator (code checks + LLM
judge, reworks in the same session) -> **sink**: `local` writes the files, `github` opens the PR.

Plan and design decisions: [docs/PLAN.md](docs/PLAN.md). Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Setup
```bash
export PATH="$HOME/.local/bin:$PATH"
unset VIRTUAL_ENV                                  # poetry would otherwise install into another project's venv
POETRY_VIRTUALENVS_IN_PROJECT=true poetry install
cp .env.example .env      # then set ANTHROPIC_API_KEY and AGENT_TARGET (+ AGENT_WORKSPACE or the GitHub settings)
```

## Run
```bash
.venv/bin/uvicorn main:app --app-dir backend --port 8000
# Swagger: http://localhost:8000/docs
curl -X POST localhost:8000/agents/run -H 'content-type: application/json' \
     -d '{"issue": "Fix the typo in README.md", "target": "local"}'
```

`target` is optional: without it the server uses `AGENT_TARGET`. Response fields: `target, source, candidate_files,
intent, trace, diagnosis, plan, proposed_patch, validation, cost_usd, turns, pr_error`, plus
- local: `applied_files`, `note`
- github: `branch`, `pr_url`

## Local or GitHub
| | `local` | `github` |
|---|---|---|
| Reads | `AGENT_WORKSPACE` | snapshot of `AGENT_PR_REPO@AGENT_PR_BASE` |
| Agent edits | a private copy (deleted after the run) | a private copy (deleted after the run) |
| Delivery | validated files written into `AGENT_WORKSPACE` (originals backed up to `.agent_backups/`) | branch + commits + PR (draft `[unverified]` if validation failed) |
| If validation fails | nothing written, diff returned in `proposed_patch` (`AGENT_LOCAL_APPLY_UNVERIFIED=true` writes anyway) | `AGENT_PR_ON_FAILED_VALIDATION`: `draft` or `none` |
| Needs | the Anthropic key | the Anthropic key + a GitHub token |

A file you edited yourself while the agent was working is never overwritten (it is reported as a conflict).
On a shared server set `AGENT_ALLOWED_TARGETS=["github"]`: the local target writes to the server's disk.

## Try it without delivering anything
```bash
.venv/bin/python scripts/poc.py --target local --workspace /path/to/project "Add a docstring to utils.py"
.venv/bin/python scripts/poc.py --target github "Fix the typo in README.md"
```
Prints the analysis, the diff that *would* be delivered, the cost and the number of turns.

## Skills
Put your skills in [skills/](skills/README.md) and enable them per role in `.env`
(`AGENT_ANALYST_SKILLS`, `AGENT_CODER_SKILLS`, `AGENT_JUDGE_SKILLS`, `AGENT_SKILLS_MODE=inject|native`).

## Safety
Enforced in code, not by prompting:
- the agent only has `Read, Grep, Glob` (analyst) and `Edit` (coder): no Bash, no Write, no web
- a PreToolUse hook (`backend/agent/guard.py`) keeps every path inside the private copy, blocks `.env*`, `.git`,
  dependency folders, absolute/`..` Glob patterns, new files, files the plan does not name, and more than
  `AGENT_PR_MAX_FILES` files
- `.env*` files are never copied into the private copy; the target repo's own `.claude/` and `CLAUDE.md` are removed
- only a sink writes anywhere, and `GitHubClient` has no merge or delete methods
- budgets: `AGENT_*_BUDGET_USD`, `AGENT_MAX_STEPS`, `AGENT_RUN_TIMEOUT`, `AGENT_MAX_CONCURRENT_RUNS`

## Test
```bash
.venv/bin/python -m pytest -v              # offline: the SDK, the judge and GitHub are faked
.venv/bin/python -m pytest -m live         # real Anthropic calls on a temp folder (a few cents)
LIVE_GITHUB_OK=1 .venv/bin/python -m pytest -m live_github   # opens a real PR: use a sandbox repo only
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```
The pipeline tests run twice, once per target (the `target` fixture in `tests/conftest.py`).

## Sample project
`SQL_Music_Store_Analysis/` is the PostgreSQL project used for live testing (point `AGENT_WORKSPACE` at a copy of it; `scripts/reset_sandbox.sh` makes one). `skills/` holds the demo skills `sql-style` and `review-checklist`.
