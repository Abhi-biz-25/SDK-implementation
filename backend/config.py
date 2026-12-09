from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_PATH = Path(__file__).parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_PATH / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    PROJECT_NAME: str = "Claude SDK Agents"
    VERSION: str = "0.1.0"
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    LOG_LEVEL: str = "INFO"

    # ---- Claude (Anthropic API) ----------------------------------------------------------------------------
    # Read from .env here and handed to the SDK explicitly (pydantic does not export .env to os.environ).
    ANTHROPIC_API_KEY: str = ""
    AGENT_MODEL: str = "claude-sonnet-5-5"  # analyst + coder
    AGENT_JUDGE_MODEL: str = "claude-sonnet-5-5"  # validator's judge
    AGENT_EFFORT: str = ""  # "", low, medium, high, xhigh or max ("" = the model's default)
    AGENT_MAX_STEPS: int = 20  # max_turns per SDK call
    AGENT_ANALYST_BUDGET_USD: float = 1.0
    AGENT_CODER_BUDGET_USD: float = 2.0  # one coder session, reworks included
    AGENT_RUN_TIMEOUT: int = 900  # seconds for a whole request
    AGENT_MAX_CONCURRENT_RUNS: int = 2  # each run = one CLI subprocess + one repo copy

    # ---- Target: where the result goes ---------------------------------------------------------------------
    # "local"  : validated edits are written into AGENT_WORKSPACE
    # "github" : validated edits become a branch + commits + pull request on AGENT_PR_REPO
    AGENT_TARGET: Literal["local", "github"] = "github"
    # Targets a request may use (a request can override AGENT_TARGET). On a shared server set ["github"].
    AGENT_ALLOWED_TARGETS: list[Literal["local", "github"]] = ["local", "github"]
    AGENT_WORKSPACE: Path = ROOT_PATH  # the folder the local target reads from and writes to
    AGENT_LOCAL_APPLY_UNVERIFIED: bool = False  # apply to the local folder even if validation failed
    AGENT_LOCAL_BACKUP: bool = True  # copy each file to AGENT_WORKSPACE/.agent_backups/<run>/ before overwriting

    # Where the github target reads code from: a snapshot of AGENT_PR_REPO@AGENT_PR_BASE
    AGENT_SNAPSHOT_ENABLED: bool = True
    AGENT_SNAPSHOT_DIR: Path = ROOT_PATH / ".agent_cache"
    # The locator step: how much repo code is handed to the analyst as a starting point
    AGENT_CANDIDATE_CHUNKS: int = 6
    AGENT_CANDIDATE_CHARS: int = 4500

    # ---- GitHub REST API (every GitHub call goes through agent/github_api.py) ------------------------------
    GITHUB_PERSONAL_ACCESS_TOKEN: str = ""  # empty disables all GitHub access
    GITHUB_API_URL: str = "https://api.github.com"  # Enterprise: https://<host>/api/v3
    GITHUB_API_TIMEOUT: int = 60
    GITHUB_CA_BUNDLE: str = ""
    GITHUB_PROXY: str = ""
    # Read-only GitHub tools given to the analyst (history, issues, PRs)
    GITHUB_READ_TOOLS: list[str] = [
        "list_commits",
        "get_commit",
        "list_issues",
        "get_issue",
        "list_pull_requests",
        "get_pull_request",
    ]

    # ---- Pull requests (github target) ---------------------------------------------------------------------
    AGENT_PR_ENABLED: bool = True
    AGENT_PR_REPO: str = "OWNER/REPO"  # fixed; the model cannot choose it
    AGENT_PR_BASE: str = "main"
    AGENT_PR_BRANCH_PREFIX: str = "agent/"
    AGENT_PR_MAX_FILES: int = 5  # most files one run may change (both targets)

    # ---- Validator -----------------------------------------------------------------------------------------
    AGENT_VALIDATION_ENABLED: bool = True
    AGENT_CODER_MAX_TRIES: int = 3  # coder runs per request: the first try plus reworks after a failed validation
    # github target, validation still failing after the last try: "draft" opens a draft PR marked [unverified],
    # "none" pushes nothing (the diff is returned in `proposed_patch`).
    AGENT_PR_ON_FAILED_VALIDATION: Literal["draft", "none"] = "draft"

    # ---- Skills (see ../skills/README.md) ---------------------------------------------------------------
    AGENT_SKILLS_DIR: Path = ROOT_PATH.parent / "skills"  # shared folder next to this project: DB/skills
    AGENT_SKILLS_MODE: Literal["inject", "native"] = "inject"
    AGENT_ANALYST_SKILLS: list[str] = []
    AGENT_CODER_SKILLS: list[str] = []
    AGENT_JUDGE_SKILLS: list[str] = []  # always injected into the judge prompt (it has no tools)


settings = Settings()
