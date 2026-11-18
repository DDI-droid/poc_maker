"""Settings and model routing.

Models are configured per *role* (orchestrator, planner, researcher, coder, security, vision) in
`models.yaml` (path from POCMAKER_MODELS, default ./models.yaml next to the backend). Every provider
must speak the OpenAI-compatible chat-completions API (Ollama, vLLM, the Sutradhar gateway, ...).
Keys come from environment variables named in the yaml, never from the yaml itself.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POCMAKER_", env_file=".env", extra="ignore")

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
    # Fix-and-verify iterations after the build (deterministic checks -> integrator agent -> checks...).
    integrate_iterations: int = 3


class Provider(BaseModel):
    base_url: str
    api_key_env: str | None = None
    timeout_s: float = 600.0

    @property
    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None


class RoleModel(BaseModel):
    provider: str
    model: str
    temperature: float = 0.3
    max_tokens: int = 4096
    supports_tools: bool = True
    supports_vision: bool = False
    # Provider-specific request fields, e.g. {"reasoning_effort": "none"} to turn off thinking on Ollama.
    extra_body: dict = {}


class ModelConfig(BaseModel):
    providers: dict[str, Provider]
    roles: dict[str, RoleModel]
    default_role: str = "orchestrator"

    def role(self, name: str) -> RoleModel:
        return self.roles.get(name) or self.roles[self.default_role]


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
    raw = yaml.safe_load(path.read_text()) if path.exists() else DEFAULT_MODELS
    return ModelConfig.model_validate(raw)
