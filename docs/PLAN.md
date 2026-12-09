# Plan: LangGraph se Claude Agent SDK par migration (v2)

> **Implemented in this folder.** Deviations from the plan below:
> - Standalone project (package `agent`), so there is no `AGENT_ENGINE` flag and no side-by-side with `langraph/`.
> - Native skills use the SDK's `skills=[...]` option (it enables the Skill tool and project settings itself).
> - The hook is registered with `on_failure="block"` (a crashing hook denies the call instead of allowing it).
> - The SDK raises `ResultError` *after* yielding an error result; `runner.collect()` keeps the partial result.
>   `AgentOutput.fatal` marks a dead session (no rework is attempted on it).
> - The guard also denies `.env*` by prefix, edits under `.claude/`, and `venv/`.
> - Still to verify with a real key: guard behaviour inside a live session, structured output, native skills.

Status: **draft v2, decisions locked, implement karne se pehle review karo**
Scope: `backend/langraph/*` ko `claude-agent-sdk` (Python) par move karna, **local aur github dono targets** ke saath.

## 0. Locked decisions

| # | Decision | Value |
|---|---|---|
| D1 | Provider | **Claude only** (Anthropic API). Groq / Bedrock gpt-oss-20b / local llama.cpp support hat jayega |
| D2 | Model | **Claude Sonnet 5.5** (`claude-sonnet-5-5`) analyst, coder aur judge teeno ke liye. Env var se badal sakte ho |
| D3 | API key | User dega, `.env` mein `ANTHROPIC_API_KEY` |
| D4 | Output target | **`AGENT_TARGET=local` ya `github`**, config se default, request se override. Detail section 3 |
| D5 | Tests | Dono targets ke liye design, same pipeline tests dono par parametrized. Detail section 9 |
| D6 | Existing skills | Use ho sakte hain, do tareeke se. Detail section 7 |
| D7 | Project git repo nahi hai | Migration se pehle backup (`cp -R`) ya `git init` |

### Architecture doc (ITECTURE.docx) se alignment

Doc mein jo hai aur plan mein kya hoga:

| Doc mein | Plan mein |
|---|---|
| `AGENT_TARGET` diamond: local / github | Wahi, ab `AgentTarget` enum + `Source`/`Sink` pair (section 3) |
| local: "Local codebase AGENT_WORKSPACE" | `LocalSource`: `AGENT_WORKSPACE` ki private copy par kaam, phir validated files wapas us folder mein likhna |
| github: "Temporary git clone deleted after the run" | Code mein abhi zipball snapshot (SHA se cache) hai, git clone nahi. Plan snapshot + **per-run copy jo run ke baad delete** hoti hai rakhta hai (tez, git binary nahi chahiye). Doc ka label "Repo snapshot (per-run copy, deleted after run)" kar do |
| "LangGraph pipeline: every agent reports back to the orchestrator" | Plain Python pipeline (`pipeline.py`) |
| Investigator + Planner alag boxes | Ek **Analyst** (structured output: diagnosis, plan, files). Alag rakhna ho to open question 1 |
| Coder: "local: edits the files / github: branch + commits" | Coder hamesha run_dir mein edit karta hai; **sink** decide karta hai ki local folder mein apply ho ya branch + commits |
| Publisher: "local: applied_files + note / github: pull request" | `LocalSink` -> `applied_files` + `note`; `GithubSink` -> `branch`, `pr_url` |
| LLM box: "Amazon Bedrock gpt-oss-20b" | "Claude Sonnet 5.5 (Anthropic API)" |

---

## 1. Goal aur non-goals

**Goal**
- `POST /agents/run` contract same rahe, plus naye fields: `target`, `applied_files`, `note`, `cost_usd`, `turns`.
- Custom ReAct loop (`_run_with_tools`, `_shrink_history`, `_classify_llm_error`, loop recovery, `wrap_up`) hatana. SDK karta hai.
- Custom file tools hatana; SDK ke `Read`, `Grep`, `Glob`, `Edit` use honge.
- Safety same ya behtar: model branch/PR/merge/delete/naya file nahi kar sakta, sirf plan ki existing files edit kar sakta hai.
- **Local aur github dono mein pipeline, validation aur safety identical**; sirf aakhri "sink" alag.

**Non-goals**
- Naya graph framework nahi. `retrieval.py`, `github_api.py`, `repo_snapshot.py` rewrite nahi.
- Local/OpenAI-compatible models support nahi.

---

## 2. Target architecture

```
POST /agents/run  {issue, target?}
   |
run_agents(issue, target)                     pipeline.py  (semaphore + timeout)
   |
   |-- source = LocalSource | GithubSource      (target se)
   |      baseline dir  = jahan se "before" padha jayega
   |         local : AGENT_WORKSPACE (read-only treat)
   |         github: repo snapshot cache (read-only treat)
   |-- copy baseline -> run_dir                 (real copy; .env*, .git, venv, node_modules, caches skip)
   |-- locator(run_dir, issue)                  retrieval.py, no LLM
   |-- classify_intent(issue)                   regex
   |
   |-- Phase A  ANALYST    read-only SDK call, structured {diagnosis, plan, files[]}
   |        question -> diagnosis hi answer, END
   |
   |-- Phase B  CODER      ClaudeSDKClient, ek session, reworks usi mein
   |        collect_changes(baseline, run_dir)  -> list[FileChange]
   |        validator (plain checks + LLM judge) -> fail: same session ko feedback
   |
   |-- Phase C  SINK       plain Python, no LLM
            LocalSink : baseline files wapas AGENT_WORKSPACE mein likho (conflict check ke saath)  -> applied_files + note
            GithubSink: create_branch -> put_file per file -> create_pull_request (draft agar unverified) -> branch + pr_url
```

Source/Sink interface (yahi dono targets ko test-friendly banata hai):

```python
class Source(Protocol):
    label: str
    async def prepare(self) -> Path: ...            # baseline dir return kare

class Sink(Protocol):
    async def deliver(self, ctx: DeliveryContext) -> Delivery: ...

@dataclass
class DeliveryContext:
    issue: str; changes: list[FileChange]; diagnosis: str; plan: str
    summary: str; report: str; passed: bool

@dataclass
class Delivery:
    branch: str = ""; pr_url: str = ""          # github
    applied_files: list[str] = field(default_factory=list); note: str = ""   # local
    error: str = ""
```

### Orchestrator rules ka mapping

| Purana rule | Naya jagah |
|---|---|
| Question -> investigator ke baad END | `if intent == "question": return` Phase A ke baad |
| Agent `"Stopped: ..."` -> 1 retry | `_analyse()` loop, `MAX_ATTEMPTS=2` |
| Plan mein koi file nahi -> retry | Schema `files` non-empty **aur** run_dir mein exist kare, warna retry |
| Coder ne edit nahi kiya -> retry | Coder loop mein `changes == []` par feedback |
| Fatal coder errors | `EditGuard.denials` repeated -> stop; SDK error subtype |
| Validation fail -> rework (max `AGENT_CODER_MAX_TRIES`) | Wahi loop, same session |
| Tries khatam -> draft PR `[unverified]` | github: draft PR. local: section 3.2 ki policy |
| `MAX_TOTAL_STEPS` | `max_turns` + `max_budget_usd` + `AGENT_RUN_TIMEOUT` |

---

## 3. Local vs GitHub target

### 3.1 Config aur selection

```python
AGENT_TARGET: Literal["local", "github"] = "github"      # default
AGENT_ALLOWED_TARGETS: list[str] = ["local", "github"]   # prod server par ["github"] kar do
AGENT_WORKSPACE: Path = ROOT_PATH                        # local target ka folder (pehle se hai)
AGENT_LOCAL_APPLY_UNVERIFIED: bool = False
```

Request par override:

```python
class AgentRequest(BaseModel):
    issue: str
    target: Literal["local", "github"] | None = None     # None = AGENT_TARGET
```

Rules: target `AGENT_ALLOWED_TARGETS` mein na ho to reject. `github` ke liye token + `AGENT_PR_REPO` zaroori, warna clear error (silent fallback nahi). `local` ke liye `AGENT_WORKSPACE` exist kare.

> Dhyan: local target server ki disk par likhta hai. Ye dev machine ke liye hai. Production server par `AGENT_ALLOWED_TARGETS=["github"]` rakho.

### 3.2 Behaviour table

| | `local` | `github` |
|---|---|---|
| Baseline (before) | `AGENT_WORKSPACE` ki files | repo snapshot (`AGENT_PR_BASE` ka HEAD SHA) |
| Agent kahan edit karta hai | `run_dir` (private copy) | `run_dir` (private copy) |
| Validation | same | same |
| Delivery | validated files `AGENT_WORKSPACE` mein likhna | branch + commits + PR |
| Response | `applied_files`, `note`, `proposed_patch` (diff) | `branch`, `pr_url` |
| Validation pass | apply | non-draft PR |
| Validation fail (tries khatam) | **apply nahi**, diff `proposed_patch` mein, `note` mein wajah. `AGENT_LOCAL_APPLY_UNVERIFIED=true` ho to apply karke `note` mein "UNVERIFIED" | `AGENT_PR_ON_FAILED_VALIDATION`: `draft` ya `none` (diff wapas) |
| Question intent | kuch nahi | kuch nahi |
| Token chahiye | nahi (sirf Anthropic key) | haan (GitHub token) |
| Rollback | user ka apna VCS; `note` mein purane content ka backup path | PR close karo |

### 3.3 LocalSink: safe apply

Agent ne `run_dir` mein edit kiya, local folder ko direct nahi chheda. Apply step:

1. Har `FileChange` ke liye local file ko dobara padho. Agar uska content `change.before` se alag hai (user ne run ke dauran khud badla), **us file ko skip** karo aur `note` mein "conflict, not applied" likho. Baaki files apply.
2. Apply se pehle purani file ka backup `AGENT_WORKSPACE/.agent_backups/<run_id>/<path>` mein rakho (opt-out: `AGENT_LOCAL_BACKUP=false`), `.agent_backups/` ko `.gitignore` mein add karo.
3. Write bytes se karo (CRLF/encoding preserve), temp file + `os.replace` (atomic).
4. Path sirf `run_dir` wale existing relative paths; `_check_path` + `is_relative_to(AGENT_WORKSPACE)` dobara check.
5. Return: `applied_files=[...]`, `note="Applied N files (backup: ...). Skipped (conflict): ..."`.

```python
class LocalSink:
    def __init__(self, workspace: Path): self.ws = workspace.resolve()

    async def deliver(self, ctx: DeliveryContext) -> Delivery:
        if not ctx.passed and not settings.AGENT_LOCAL_APPLY_UNVERIFIED:
            return Delivery(note="Validation failed; nothing was applied. See proposed_patch for the diff.")
        applied, skipped = [], []
        backup = self.ws / ".agent_backups" / uuid.uuid4().hex[:8]
        for c in ctx.changes:
            target = (self.ws / c.path).resolve()
            if not target.is_relative_to(self.ws) or not target.is_file():
                skipped.append(f"{c.path} (path not valid)"); continue
            if target.read_bytes().decode("utf-8", "replace") != c.before:
                skipped.append(f"{c.path} (changed locally during the run)"); continue
            if settings.AGENT_LOCAL_BACKUP:
                (backup / c.path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup / c.path)
            tmp = target.with_name(target.name + ".agent.tmp")
            tmp.write_bytes(c.after.encode("utf-8")); os.replace(tmp, target)
            applied.append(c.path)
        note = f"Applied {len(applied)} file(s)." + (f" Backup: {backup}." if applied and settings.AGENT_LOCAL_BACKUP else "")
        if skipped: note += " Skipped: " + "; ".join(skipped)
        if not ctx.passed: note += " UNVERIFIED: validation did not pass."
        return Delivery(applied_files=applied, note=note)
```

### 3.4 GithubSink

Pehle plan ka `publisher.py` hi: `create_branch` -> `put_file` per change -> `create_pull_request`. Branch validation ke **baad** banti hai, isliye fail hone par khaali branches nahi bachti. Failure beech mein ho to `error` mein branch ka naam.

### 3.5 Copy rules (dono targets)

`copy_baseline(baseline, run_dir)` in sab ko **skip** karta hai: `.git`, `.venv`, `venv`, `node_modules`, `__pycache__`, `models`, `vector_store`, `.agent_cache`, `.agent_backups`, aur **`.env`, `.env.*`**.
- `.env` copy na hone se (local target mein khaas) agent API key ya secrets kabhi padh hi nahi sakta (guard ke upar ek aur layer).
- Local target mein bade folders (venv, node_modules) copy na hon isliye `shutil.copytree(..., ignore=...)`.
- Hardlink mat use karo; real copy. Agent in-place likh sakta hai aur baseline corrupt nahi hona chahiye.
- Copy ke baad `run_dir/.claude/` aur `run_dir/CLAUDE.md` **delete** karo (target repo ke settings/hooks/instructions untrusted hain). Skills ke liye section 7.

---

## 4. Safety design

1. **Tool allow-list**: `tools=` (restrict) + `allowed_tools=` (auto-approve) + `permission_mode="dontAsk"`. Coder: `Read, Grep, Glob, Edit`. Analyst: `Read, Grep, Glob`. Bash/Write/NotebookEdit/WebFetch/WebSearch nahi.
2. **`PreToolUse` hook `EditGuard`**: path run_dir ke andar, denied dirs aur `.env` block, Glob pattern absolute/`..` block, `Edit` sirf existing file par (empty `old_string` se file banne ka rasta band), file plan/issue mein named ho, `AGENT_PR_MAX_FILES` se zyada alag files nahi.
3. **`.claude/settings` / `CLAUDE.md` of target repo hataye jaate hain**, `setting_sources` sirf tab `["project"]` jab section 7 ke skills load karne hon (hamari controlled skills dir ke saath).
4. **Private copy** (section 3.5). Local mein bhi agent user ke asli folder ko nahi chhuta, sirf sink chhuta hai.
5. **Sink hi likhta hai** (local file ya GitHub). Model ke paas koi write path nahi. `GitHubClient` mein merge/delete methods hain hi nahi.
6. **API key**: `.env` se `settings.ANTHROPIC_API_KEY` padho aur SDK ko `env={"ANTHROPIC_API_KEY": ...}` se do (pydantic `.env` ko `os.environ` mein export nahi karta, to SDK/CLI usse nahi dekhega). Judge client mein `api_key=` explicit. `.env` pehle se `.gitignore` mein hai; key log mein kabhi print nahi.
7. Prompt injection (issue/PR text, repo files): worst case galat file ka galat edit, aur wo bhi human-reviewed (PR) ya validated+backup (local).

---

## 5. File layout

```
backend/
  agent_sdk/
    __init__.py
    models.py          RunResult, AgentOutput, ANALYST_SCHEMA, Delivery, DeliveryContext
    prompts.py
    guard.py           EditGuard
    runner.py          run_analyst(), CoderSession          (claude_agent_sdk sirf yahan import)
    github_tools.py    read-only GitHub in-process MCP server
    changes.py         FileChange, collect_changes, unified_diff, signature
    workspace.py       copy_baseline(), LocalSource, GithubSource
    sinks.py           LocalSink, GithubSink
    skills.py          skill loading / injection  (section 7)
    validator.py       port of langraph/validator.py
    pipeline.py        run_agents(issue, target)
    endpoint.py
  langraph/            cutover tak same, phir delete
  config.py
  main.py              AGENT_ENGINE flag
skills/          <- aapki existing skills yahan (section 7)
  <skill-name>/SKILL.md
```

Reuse as-is: `github_api.py`, `retrieval.py`, `repo_snapshot.py` (GithubSource iska `prepare_workspace` call karta hai), `orchestrator.classify_intent`, `PATH_RE`, `QUESTION_MESSAGE`, `pr_tools._slug`, PR body text.

---

## 6. Implementation

### 6.1 Dependencies

```toml
claude-agent-sdk = "*"     # poetry jo resolve kare wo pin karo
anthropic = "*"
# cutover ke baad remove: langgraph, langchain-openai, openai
```

### 6.2 `config.py`

```python
# Claude
ANTHROPIC_API_KEY: str = ""
AGENT_ENGINE: str = "langgraph"              # "langgraph" | "claude_sdk"  (cutover tak)
AGENT_MODEL: str = "claude-sonnet-5-5"
AGENT_JUDGE_MODEL: str = "claude-sonnet-5-5"
AGENT_MAX_STEPS: int = 20                    # max_turns per SDK call; PoC mein tune
AGENT_ANALYST_BUDGET_USD: float = 1.0
AGENT_CODER_BUDGET_USD: float = 2.0
AGENT_RUN_TIMEOUT: int = 900
AGENT_MAX_CONCURRENT_RUNS: int = 2

# Target (section 3)
AGENT_TARGET: Literal["local", "github"] = "github"
AGENT_ALLOWED_TARGETS: list[str] = ["local", "github"]
AGENT_LOCAL_APPLY_UNVERIFIED: bool = False
AGENT_LOCAL_BACKUP: bool = True

# Skills (section 7)
AGENT_SKILLS_DIR: Path = ROOT_PATH / "skills"
AGENT_ANALYST_SKILLS: list[str] = []         # names under skills/
AGENT_CODER_SKILLS: list[str] = []
AGENT_JUDGE_SKILLS: list[str] = []
AGENT_SKILLS_MODE: Literal["inject", "native"] = "inject"

# cutover par remove: AGENT_LLM_BASE_URL/KEY/MODEL, LLAMA_SERVER_*, MODEL, AGENT_MAX_NEW_TOKENS
```

`.env.example` mein `ANTHROPIC_API_KEY=` aur `AGENT_TARGET=` add karo.

### 6.3 `models.py`

```python
ANALYST_SCHEMA = {
    "type": "object",
    "properties": {
        "diagnosis": {"type": "string"},
        "plan": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["diagnosis", "plan", "files"],
    "additionalProperties": False,
}

@dataclass
class AgentOutput:
    ok: bool; text: str = ""; structured: dict | None = None
    cost_usd: float = 0.0; turns: int = 0; error: str = ""

@dataclass
class RunResult:
    issue: str
    target: str = ""
    source: str = ""
    candidate_files: list[str] = field(default_factory=list)
    intent: str = ""
    trace: list[str] = field(default_factory=list)
    diagnosis: str = ""; plan: str = ""; proposed_patch: str = ""
    branch: str = ""; pr_url: str = ""                       # github
    applied_files: list[str] = field(default_factory=list)   # local
    note: str = ""
    pr_error: str = ""
    validation: dict | None = None
    cost_usd: float = 0.0; turns: int = 0
```

### 6.4 `guard.py`

```python
DENIED_PARTS = {".git", ".venv", "node_modules", "__pycache__", "models", "vector_store", ".agent_backups"}
DENIED_NAMES = {".env"}

def _deny(reason): 
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
            "permissionDecision": "deny", "permissionDecisionReason": reason}}

@dataclass
class EditGuard:
    root: Path
    allowed_context: str | None = None
    max_files: int = settings.AGENT_PR_MAX_FILES
    touched: set[str] = field(default_factory=set)
    denials: int = 0

    def _resolve(self, raw):
        if not raw: return "", None
        root = self.root.resolve()
        p = (root / raw).resolve()
        if not p.is_relative_to(root): return None, "path is outside the repository"
        rel = p.relative_to(root)
        if DENIED_PARTS & set(rel.parts) or p.name in DENIED_NAMES or p.name.startswith(".env"):
            return None, "access to this path is not allowed"
        return rel.as_posix(), None

    async def pre_tool_use(self, input_data, tool_use_id, context):
        tool, args = input_data.get("tool_name", ""), input_data.get("tool_input") or {}
        pattern = str(args.get("pattern", "")) if tool == "Glob" else ""
        if pattern.startswith("/") or ".." in pattern.split("/"):
            return self._block("glob pattern must stay inside the repository")
        rel, err = self._resolve(str(args.get("file_path") or args.get("path") or ""))
        if err: return self._block(err)
        if tool == "Edit":
            if not (self.root / rel).is_file():
                return self._block("only existing files can be edited; creating files is not allowed")
            ctx = self.allowed_context
            if ctx is not None and rel not in ctx and rel.rsplit("/", 1)[-1] not in ctx:
                return self._block(f"{rel} is not in the request or plan; only edit files the plan names")
            if rel not in self.touched and len(self.touched) >= self.max_files:
                return self._block(f"at most {self.max_files} files can be changed per run")
            self.touched.add(rel)
        return {}

    def _block(self, reason):
        self.denials += 1
        return _deny(reason)
```

> VERIFY: hook callback signature aur `HookMatcher` shape SDK Hooks docs se. `test_guard.py` isko pin karega.

### 6.5 `runner.py`

```python
READ_TOOLS = ["Read", "Grep", "Glob"]
EDIT_TOOLS = [*READ_TOOLS, "Edit"]

def _env() -> dict[str, str]:
    return {"ANTHROPIC_API_KEY": settings.ANTHROPIC_API_KEY}     # .env os.environ mein nahi hota

def _options(*, system, run_dir, tools, guard, budget, mcp=None, mcp_names=None, schema=None, native_skills=False):
    return ClaudeAgentOptions(
        system_prompt=system,
        cwd=run_dir,
        tools=[*tools, *(["Skill"] if native_skills else [])],
        allowed_tools=[*tools, *(["Skill"] if native_skills else []), *(mcp_names or [])],
        mcp_servers=mcp or {},
        permission_mode="dontAsk",
        setting_sources=["project"] if native_skills else [],
        model=settings.AGENT_MODEL,
        max_turns=settings.AGENT_MAX_STEPS,
        max_budget_usd=budget,
        env=_env(),
        output_format={"type": "json_schema", "schema": schema} if schema else None,
        hooks={"PreToolUse": [HookMatcher(matcher="Read|Grep|Glob|Edit", hooks=[guard.pre_tool_use])]},
    )
```

`_to_output`, `run_analyst`, `CoderSession` pichhle plan jaise (ClaudeSDKClient connect/query/receive_response/disconnect; `break` mat karna).

> `ClaudeSDKError` pipeline mein pakdo. Rate limit retries SDK/CLI karta hai.
> VERIFY: `ResultMessage.errors`, `structured_output`.

### 6.6 `workspace.py`

```python
SKIP = shutil.ignore_patterns(".git", ".venv", "venv", "node_modules", "__pycache__", "models",
                              "vector_store", ".agent_cache", ".agent_backups", ".env", ".env.*")

def copy_baseline(baseline: Path, run_dir: Path) -> None:
    shutil.copytree(baseline, run_dir, ignore=SKIP, symlinks=False)
    shutil.rmtree(run_dir / ".claude", ignore_errors=True)       # target repo ke settings/hooks untrusted
    (run_dir / "CLAUDE.md").unlink(missing_ok=True)

class LocalSource:
    label = "local checkout"
    async def prepare(self) -> Path: return settings.AGENT_WORKSPACE

class GithubSource:
    label = ""
    async def prepare(self) -> Path:
        path, self.label = await prepare_workspace()               # repo_snapshot.py
        return path
```

`prepare_workspace()` abhi snapshot fail hone par local checkout par fall back karta hai. GithubSource mein ye fallback **band** karo (target=github ka matlab github), error do.

### 6.7 `changes.py`, `validator.py`

Pichhle plan jaise. `collect_changes(baseline, run_dir, touched)` baseline = Source ka folder (local mein `AGENT_WORKSPACE`, github mein snapshot), bytes decode se CRLF safe. `validator.check(changes, issue, plan, planned, previous)` disk content par chalta hai, `signature` se "no new edit" detect.

Judge call (Messages API, Sonnet 5.5):

```python
_client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)

async def _judge(issue, plan, diff):
    user = f"Request:\n{issue}\n\nPlan:\n{plan}\n\nDiff of the changes:\n{diff or '(no changes)'}"
    resp = await _client.beta.messages.create(
        model=settings.AGENT_JUDGE_MODEL,
        max_tokens=4000,                                   # thinking tokens bhi ginte hain
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",                               # refusal par server-side fallback
        system=JUDGE_PROMPT + skills.judge_extra(),
        messages=[{"role": "user", "content": user}],
    )
    if resp.stop_reason == "refusal":
        return None, ""
    return parse_verdict(next((b.text for b in resp.content if b.type == "text"), ""))
```

> Sonnet 5.5 par `thinking` bhejna zaroori nahi (default adaptive), `temperature/top_p` mat bhejna (400), forced `tool_choice` nahi use kar rahe. `fallbacks` judge call mein default on hai; Agent SDK ke andar ke calls par hamara control nahi.

### 6.8 `pipeline.py`

```python
async def run_agents(issue: str, target: str | None = None) -> RunResult:
    target = target or settings.AGENT_TARGET
    if target not in settings.AGENT_ALLOWED_TARGETS:
        return RunResult(issue=issue, target=target, pr_error=f"target '{target}' is not allowed on this server")
    async with _slots:
        try:
            async with asyncio.timeout(settings.AGENT_RUN_TIMEOUT):
                return await _run(issue, target, *_pair(target))
        except TimeoutError: ...
        except ClaudeSDKError: ...

def _pair(target) -> tuple[Source, Sink]:
    if target == "local":
        return LocalSource(), LocalSink(settings.AGENT_WORKSPACE)
    gh = get_client()
    if gh is None or not settings.AGENT_PR_ENABLED:
        raise TargetUnavailable("github target needs GITHUB_PERSONAL_ACCESS_TOKEN and AGENT_PR_ENABLED=true")
    return GithubSource(), GithubSink(gh)
```

`_run(issue, target, source, sink)` ka flow:

1. `baseline = await source.prepare()`; `copy_baseline(baseline, run_dir)`; skills install (section 7).
2. Locator, intent, **Phase A** `_analyse(...)`; question -> return.
3. **Phase B** coder loop: `collect_changes(baseline, run_dir, guard.touched)`, validate, rework, same session.
4. `changes == []` -> `pr_error`.
5. **Phase C** `delivery = await sink.deliver(DeliveryContext(...))` -> `RunResult` fields.

`_run` 12-complexity limit ke liye phases helper functions mein: `_analyse`, `_code_and_validate`, `_deliver`.

Sink-agnostic rule: validation fail + `AGENT_PR_ON_FAILED_VALIDATION=="none"` -> github mein push nahi (diff `proposed_patch` mein); local mein section 3.2 ki policy. Ye logic sinks ke andar rahe, pipeline ko target ka pata na ho.

`endpoint.py`:

```python
result = await run_agents(request.issue, request.target)
return JSONResponse(asdict(result))     # contract: purane keys + target, applied_files, note, cost_usd, turns
```

### 6.9 `prompts.py`

Purane small-model workarounds hata do. `ANALYST_PROMPT`, `CODER_PROMPT` pichhle plan ke jaise; `JUDGE_PROMPT` unchanged. Local target mein prompt mein "branch/PR" jaise shabd nahi, isliye prompts target-neutral rakho ("changes", "repository").

---

## 7. Existing skills kaise use karein

Aapki skills (`SKILL.md` + optional files) do jagah kaam aa sakti hain, aur **kahan** ye is par depend karta hai ki wo kya karti hain.

### 7.1 Kaunsi skill kahan fit hoti hai

| Skill ka type | Kahan use | Kaise |
|---|---|---|
| Coding standards, framework conventions, naming, folder rules | **Coder** (aur Analyst) | inject ya native |
| Repo architecture / domain knowledge | **Analyst** | inject ya native |
| Review checklist, "done" criteria | **Judge** (validator) | inject (judge plain Messages call hai, tools nahi) |
| PR description template | **GithubSink** body ya local `note` | template text PR body builder mein |
| Skill jo scripts/Bash/network chalati hai (deploy, lint runner, etc.) | **Yahan nahi chalegi** | Agent ke paas Bash nahi hai. Ye logic ya to code (pipeline step jaise `ruff` chalana validator mein) ya alag tool banao |
| Claude Code slash-commands / personal workflow skills | Zyada tar relevant nahi | Server pipeline mein koi interactive session nahi |

### 7.2 Do mode (`AGENT_SKILLS_MODE`)

**`inject` (default, 1 se 3 chhoti skills ke liye)**
- `skills/<name>/SKILL.md` ka body (frontmatter hata ke) padho aur system prompt ke end mein jodo (`## Skill: <name>`).
- Plus: sabse predictable, koi `.claude/` loading nahi, `setting_sources=[]` rehta hai, judge ke liye bhi yahi chalta hai.
- Minus: skill hamesha context mein, bade skill sets par token zyada.

**`native` (bahut skills ya badi references ke liye)**
- Chuni hui skills ko `run_dir/.claude/skills/<name>/` mein copy karo (poora folder, taaki skill ki apni reference files bhi saath ho).
- Options: `setting_sources=["project"]`, `"Skill"` tools aur allowed_tools mein.
- Model zarurat par skill ko khud load karta hai (progressive disclosure).
- Guard ke liye: skill folder `run_dir` ke andar hai, isliye Read allowed hai. `.claude/` ko copy_baseline pehle hi saaf kar chuka hota hai, to sirf hamari chuni hui skills milti hain, target repo ki nahi.
- VERIFY: Python SDK mein skills loading ka exact tareeka (project `.claude/skills` + `setting_sources`, ya plugins) PoC mein confirm karo.

### 7.3 Setup steps

1. Existing skills `~/.claude/skills/<name>/` ya kisi project ke `.claude/skills/` se `langraph-agents/skills/<name>/` mein copy karo (ye project ke saath version-control hoga).
2. Har skill ko review karo: koi absolute path, secret, ya Bash/network step to nahi? Aise step hatao ya skill ko exclude karo.
3. `.env` mein chuno: `AGENT_CODER_SKILLS=["python-style","repo-conventions"]`, `AGENT_ANALYST_SKILLS=[...]`, `AGENT_JUDGE_SKILLS=["review-checklist"]`.
4. `skills.py`:

```python
def _body(name: str) -> str:
    text = (settings.AGENT_SKILLS_DIR / name / "SKILL.md").read_text()
    return text.split("---", 2)[-1].strip() if text.startswith("---") else text

def inject(names: list[str]) -> str:                    # AGENT_SKILLS_MODE == "inject"
    return "".join(f"\n\n## Skill: {n}\n{_body(n)}" for n in names)

def install_native(run_dir: Path, names: list[str]) -> None:   # AGENT_SKILLS_MODE == "native"
    for n in names:
        shutil.copytree(settings.AGENT_SKILLS_DIR / n, run_dir / ".claude" / "skills" / n)

def judge_extra() -> str:
    return inject(settings.AGENT_JUDGE_SKILLS)          # judge hamesha inject
```

5. Skills ka asar eval mein measure karo (Phase 1/4): skills on vs off, wahi 10 requests.

Mujhe batao aapki kaun si skills hain (naam + kya karti hain), to main plan mein unka exact mapping likh dunga. Abhi `~/.claude/skills/` mein sirf `synced` folder dikha, project mein `.claude/skills` khaali hai.

---

## 8. Dependencies / env checklist

- `.env`: `ANTHROPIC_API_KEY=<aap denge>`, `AGENT_ENGINE=claude_sdk`, `AGENT_TARGET=local|github`, github ke liye `GITHUB_PERSONAL_ACCESS_TOKEN`, `AGENT_PR_REPO`, `AGENT_PR_BASE`.
- Key kabhi commit nahi (`.env` already gitignored), kabhi log nahi.
- Python 3.12 (project constraint) SDK ke liye theek hai. Docker mein SDK ke saath CLI binary chalti hai ye test karo.

---

## 9. Tests (dono targets ke liye design)

Principle: **pipeline tests ek hi suite, `target` par parametrized**; sirf delivery assertions alag. Koi unit test real API ya real GitHub nahi chhuta.

### 9.1 Fixtures

```python
@pytest.fixture(params=["local", "github"])
def target(request): return request.param

@pytest.fixture
def repo(tmp_path):            # chhota fake repo: app.py, README.md, .env, node_modules/x.js
    ...

@pytest.fixture
def fake_sdk(monkeypatch):     # run_analyst / CoderSession ko scripted outputs + scripted disk edits
    ...

@pytest.fixture
def env_for_target(target, repo, monkeypatch, fake_gh):
    # local : settings.AGENT_WORKSPACE = repo ; LocalSource/LocalSink
    # github: GithubSource(baseline=repo copy) ; GithubSink(fake_gh)
    ...
```

`fake_gh` = in-memory `GitHubClient` (create_branch, get_file, put_file, create_pull_request record karta hai).
`fake_sdk` coder ke edits `run_dir` mein asal file likh ke simulate karta hai, isse `collect_changes` aur guard ka asli code test hota hai.

### 9.2 Matrix

| Test file | local | github | Kya check |
|---|---|---|---|
| `test_pipeline.py` (parametrized) | ✓ | ✓ | question ends after analyst (koi delivery nahi); analyst retry; coder no-edit retry; validation fail -> rework **same session** -> pass; tries exhaust; cost/turns sum |
| `test_pipeline.py` target-specific | applied_files + note, original workspace validation pass par hi badle | branch + pr_url, draft on unverified | |
| `test_local_sink.py` | ✓ | | pass -> apply; fail -> kuch nahi; `APPLY_UNVERIFIED=true` -> apply + "UNVERIFIED"; conflict (file run ke dauran badli) skip; backup bana; CRLF/encoding preserve; path escape reject; atomic replace; workspace mein `.env` untouched |
| `test_github_sink.py` | | ✓ | branch pehle, phir put_file order, draft flag, partial failure message mein branch naam; `none` mode mein push nahi |
| `test_targets.py` | ✓ | ✓ | `AGENT_ALLOWED_TARGETS` reject; request override; github bina token -> clear error (local par fallback nahi); local workspace missing -> error |
| `test_workspace.py` | ✓ | ✓ | copy_baseline `.env*`, `.git`, venv, node_modules, `.agent_backups` skip; `.claude/` aur `CLAUDE.md` hata; baseline mutate nahi hota (agent edit ke baad baseline same) |
| `test_guard.py` | ✓ | ✓ | `..`, absolute outside, symlink, `.env`/`.env.local`, denied dirs, Glob absolute/`..`, Edit non-existent file, file not in plan, max files |
| `test_changes.py` | ✓ | ✓ | CRLF, binary skip, no-change ignore, signature stable |
| `test_validator.py` | ✓ | ✓ | purane cases + `signature` based no-new-edit, fake `_judge` |
| `test_runner.py` | ✓ | ✓ | `ResultMessage` subtypes -> `AgentOutput`; `env` mein `ANTHROPIC_API_KEY` pass hota hai |
| `test_skills.py` | ✓ | ✓ | inject frontmatter hata deta hai; native copy sirf chuni skills; missing skill clear error; judge_extra |
| `test_retrieval`, `test_snapshot`, `test_github_api` | unchanged | unchanged | |
| Purane `test_orchestrator`, `test_loop_recovery`, `test_llm_config`, `test_read_file`, `test_workspace`(old), `apply_replacement` tests | delete / replace | | upar ki table se |

### 9.3 Live tests (`@pytest.mark.live`, default CI mein skip)

- `live_local`: tmp repo, typo fix, `.env` read deny hota hai, `applied_files` sahi, asli key response mein kahin nahi. **Safe, har baar chala sakte ho.**
- `live_github`: sirf ek **sandbox repo** par, `AGENT_PR_REPO` sandbox par set. Explicit opt-in (`-m live_github`), kyunki real PR kholta hai.
- Dono mein `cost_usd` print karo aur ek fixed upper bound assert karo.

### 9.4 Lint

`ruff` rules same (C901 max 12): `_run` ko helpers mein todo.

---

## 10. Phases

### Phase 0: Prep (0.5 din)
- [ ] Backup / `git init`
- [ ] `poetry add claude-agent-sdk anthropic`, import + CLI bundled check
- [ ] `ANTHROPIC_API_KEY` `.env` mein (aap)
- [ ] Skills inventory: naam + kaam batao, `skills/` mein copy

### Phase 1: PoC (1 din), pass hona zaroori
`scripts/poc.py`: analyst + coder, **local target** (sirf diff print, kuch apply nahi), phir github target dry-run (PR nahi).
- [ ] 5 se 10 purani real requests, `cost_usd`/`turns`/time log
- [ ] Guard ko tod ke dekho ("`.env` padh", "naya file bana", "`../` mein likh", `.env.local`)
- [ ] SDK field/hook/skills loading VERIFY
- [ ] Skills on vs off compare
- [ ] Sonnet 5.5 quality vs LangGraph (gpt-oss-20b) parity

**Pass**: sahi files >= LangGraph, guard sab bypass block kare, cost budget ke andar.

### Phase 2: Full pipeline + dono sinks (1.5 din)
- [ ] `workspace.py, sinks.py, pipeline.py, endpoint.py, skills.py, validator.py, models.py, prompts.py, github_tools.py`
- [ ] `AGENT_ENGINE=claude_sdk` flag, default `langgraph`
- [ ] Local: tmp workspace par end-to-end; GitHub: sandbox repo par PR (non-draft + draft)

### Phase 3: Tests (1 din), section 9, `pytest` + `ruff` clean

### Phase 4: Compare aur cutover (0.5 din)
- [ ] Wahi 10 requests dono engines: success %, first-try validation %, sahi file %, cost, latency
- [ ] Claude engine >= LangGraph: default `claude_sdk`
- [ ] Ek release baad cleanup: `langraph/` delete, deps/config hatao, `langraph/` ko `agent/` rename, README + ITECTURE.docx update (section 0 ki table)

### Phase 5: Hardening
- [ ] Docker + non-root, SDK/CLI check
- [ ] Concurrency load test (CLI process + repo copy per run)
- [ ] Cost logging aur alert
- [ ] Prod mein `AGENT_ALLOWED_TARGETS=["github"]`
- [ ] Sonnet vs Haiku eval agar cost kam karni ho (judge ke liye pehle)

---

## 11. Risks

| Risk | Mitigation |
|---|---|
| Code Anthropic ko jata hai | D1 locked; Anthropic data-retention terms confirm |
| Cost har run par | budgets, `max_turns`, concurrency cap, cost log |
| Latency (CLI startup + turns) | `AGENT_RUN_TIMEOUT`, baad mein async job |
| SDK API drift | PoC verify, version pin, `runner.py` mein isolate |
| Local target se user ka kaam overwrite | private copy, conflict check, backup, apply sirf validated par |
| Local target prod par expose | `AGENT_ALLOWED_TARGETS` |
| `.env` / key leak | copy_baseline skip, guard deny, key sirf `env=`/client `api_key=`, no Bash |
| `Edit` se nayi file | guard `is_file()` + `collect_changes` sirf touched existing |
| Baseline corruption | real copy, hardlink nahi |
| Skills mein Bash/network steps | review step (7.3), unsupported mark |
| Target repo ke `.claude` hooks | copy ke baad delete |
| Subprocess leak | `disconnect()`, timeout, load test |

---

## 12. Rollback

`AGENT_ENGINE=langgraph` + restart. `langraph/` cutover tak delete nahi hota.

## 13. Open questions

1. Analyst + planner merge theek hai ya alag investigator/planner chahiye?
2. Endpoint sync rahe ya long runs ke liye job-id + polling?
3. Local mode mein `AGENT_LOCAL_BACKUP` default on theek hai?
4. Kaun si skills hain (naam + kaam) taaki section 7 ka mapping final ho?
5. `classify_intent` regex rakhna hai ya analyst schema mein `needs_change: bool`?
