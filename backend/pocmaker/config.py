"""Settings and model routing.

Models are configured per *role* (orchestrator, planner, researcher, coder, security, vision) in
`models.yaml` (path from POCMAKER_MODELS_FILE, default ./models.yaml next to the backend). Every provider
must speak the OpenAI-compatible chat-completions API (Ollama, vLLM, OpenAI, the Sutradhar gateway, ...).
Keys come from environment variables named in the yaml, never from the yaml itself. Those variables may be set
in the shell or in a `.env` file at the repo root or in backend/ (both git-ignored); the shell wins.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
ENV_FILES = (REPO_DIR / ".env", BACKEND_DIR / ".env")

# Load provider keys (OPENAI_API_KEY, SUTRADHAR_API_KEY, ...) into the process environment. pydantic-settings
# alone only reads POCMAKER_* fields from .env and never exports anything, so keys there were invisible.
for _f in ENV_FILES:
    load_dotenv(_f, override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POCMAKER_", env_file=ENV_FILES, extra="ignore")

    data_dir: Path = REPO_DIR / "data"
    models_file: Path = BACKEND_DIR / "models.yaml"
    frontend_dist: Path = REPO_DIR / "frontend" / "dist"
    # Max agents running at once (a local model serialises anyway; a gateway can take more).
    max_parallel_agents: int = 4
    # Clarification: the orchestrator stops asking after this many rounds and records assumptions.
    max_clarify_rounds: int = 3
    host: str = "127.0.0.1"
    port: int = 8900
    # Port range handed out to deployed POCs.
    deploy_port_start: int = 9100
    # Clone the survey's "base" repo into the workspace for adapt strategies. Off by default: small models get
    # lost in large codebases; the survey still feeds the plan as reference.
    adapt_clone: bool = False
    # DPA connector = DPA's Bitbucket (Cloud) workspace. Only the repos listed here are ever visible to agents, even if
    # the token can read more. Credentials come from the environment (.env), never from here: BITBUCKET_ACCESS_TOKEN
    # (repository/workspace access token) or BITBUCKET_API_TOKEN (Atlassian API token, Bearer; with BITBUCKET_EMAIL, Basic) with
    # read:repository scope). Unset workspace: the dummy DPA catalog is used instead.
    bitbucket_workspace: str | None = None
    bitbucket_repos: str = "healthcare_poc,social_listening"
    # Publish every POC to Bitbucket (gitpush.py): a repo per POC, main for the first live build, a branch + pull
    # request per change. Same credentials; the token needs admin/write/read:repository and read/write:pullrequest.
    bitbucket_push: bool = False
    bitbucket_push_workspace: str | None = None  # default: bitbucket_workspace
    bitbucket_project: str | None = None  # optional: one project for all POC repos (else the default project)
    bitbucket_project_per_poc: bool = False  # optional: a new project per POC (needs workspace admin)
    # DPA's Sutradhar as a model choice for the POCs' own AI features (offered in chat next to OpenAI and any other
    # OpenAI-compatible endpoint). The URL must be reachable from the deployed POC. On-prem with no auth enforced, so
    # no key is asked unless sutradhar_key_required. Default: the vLLM head node, verified 2026-11-23 to accept the
    # POCs' requests; the orchestrator gateway (http://10.204.240.90:8011/v1) was down that day.
    sutradhar_base_url: str = "http://10.204.240.167:8888/v1"
    sutradhar_model: str = "mimo-v2.6-flash"
    sutradhar_key_required: bool = False
    # Login and collaboration (auth.py). Off: single-user, every request is the local user (tests, scripted runs).
    # On: users sign up / log in; each POC is visible to its owner and the colleagues it is shared with.
    auth_required: bool = False
    allow_signup: bool = True
    secure_cookies: bool = False  # true behind HTTPS
    # GitHub research (search_github / github_repo tools, GitHub as a survey source, cloning a GitHub base).
    # Off for now: not finished, and unauthenticated search hits GitHub's rate limit. POCMAKER_GITHUB_ENABLED=true.
    github_enabled: bool = False
    # Fix-and-verify iterations after the build (deterministic checks -> integrator agent -> checks...).
    integrate_iterations: int = 3
    # Repair passes when the build checks still fail after integration: unfinished tasks get another coding agent,
    # then the integrator fixes what the checks still report. A build that still fails is not deployed.
    repair_cycles: int = 12  # repair passes before giving up; stops as soon as the build works
    # Design review rounds: screenshots -> vision model review -> UI fix agent (0 turns it off).
    ui_review_rounds: int = 2
    # Acceptance tests: a tester agent writes API tests + UI click-through flows from the brief and contracts; the
    # build checks run them and the integrator fixes the app until they pass.
    acceptance_tests: bool = True
    acceptance_fix_passes: int = 3  # once the build works: passes on failing acceptance tests (rolled back if they break it)
    # Sandbox for agent shell commands, build checks and POC processes: auto (bubblewrap when usable, else a clean
    # environment only), bwrap (required), off. See sandbox.py.
    sandbox: str = "auto"
    bwrap_path: str | None = None
    # Voice input in the chat composer (POST /api/transcribe, model from the `transcribe` role in models.yaml).
    # None = the model detects the language, so mixed Hindi/English speech works; e.g. "en" or "hi" to force one.
    transcribe_language: str | None = None


class Provider(BaseModel):
    base_url: str
    api_key_env: str | None = None
    # Whole-request read timeout (calls are non-streaming). On-prem mimo's long generations take 1000-1340 s under
    # load; 600 s cut them off. A read timeout is not retried, so this must cover the slowest real generation.
    timeout_s: float = 2400.0
    retries: int = 2  # extra attempts after a dropped connection or a 429/5xx (each attempt is logged and audited)

    @property
    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None


class RoleModel(BaseModel):
    provider: str
    model: str
    # None = don't send it (OpenAI reasoning models accept only their default).
    temperature: float | None = 0.3
    max_tokens: int = 4096
    # Request field carrying max_tokens: OpenAI's newer models require "max_completion_tokens".
    token_param: str = "max_tokens"
    supports_tools: bool = True
    supports_vision: bool = False
    # Provider-specific request fields, e.g. {"reasoning_effort": "none"} to turn off thinking on Ollama.
    extra_body: dict = {}
    # Applied on top of extra_body when a call sends tools, e.g. {"reasoning_effort": "none"}: OpenAI's
    # gpt-6-luna rejects function tools with reasoning on in /v1/chat/completions.
    tool_extra_body: dict = {}


class ModelConfig(BaseModel):
    providers: dict[str, Provider]
    roles: dict[str, RoleModel]
    default_role: str = "orchestrator"

    def role(self, name: str) -> RoleModel:
        return self.roles.get(name) or self.roles[self.default_role]

    def optional_role(self, name: str) -> RoleModel | None:
        """A role that has no fallback (e.g. `transcribe`: a chat model can't take audio). None when not configured."""
        rm = self.roles.get(name)
        return rm if rm is not None and rm.provider in self.providers else None


DEFAULT_MODELS = {
    "providers": {"ollama": {"base_url": "http://127.0.0.1:11434/v1"}},
    "roles": {
        "orchestrator": {"provider": "ollama", "model": "qwen3.5:9b"},
    },
}


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s


@lru_cache
def get_models() -> ModelConfig:
    path = get_settings().models_file
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else DEFAULT_MODELS
    return ModelConfig.model_validate(raw)
