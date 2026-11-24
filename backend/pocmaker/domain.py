"""Domain objects shared by the pipeline, the store and the API (and mirrored in frontend/src/types.ts)."""

from __future__ import annotations

import json
import time
import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def now() -> float:
    return time.time()


class Stage(str, Enum):
    INTAKE = "intake"  # waiting for the first description
    CLARIFY = "clarify"  # orchestrator <-> user back-and-forth
    SURVEY = "survey"  # parallel survey of existing work + components (+ security scan)
    PLAN = "plan"  # plan agent builds the plan
    DEVELOP = "develop"  # rounds of parallel coding agents
    DEPLOY = "deploy"  # dockerize + run on this machine
    LIVE = "live"  # deployed; chat keeps iterating
    FAILED = "failed"


STAGE_ORDER = [Stage.INTAKE, Stage.CLARIFY, Stage.SURVEY, Stage.PLAN, Stage.DEVELOP, Stage.DEPLOY, Stage.LIVE]


class Attachment(BaseModel):
    id: str = Field(default_factory=lambda: new_id("att_"))
    filename: str
    mime: str
    kind: Literal["text", "pdf", "document", "presentation", "spreadsheet", "image", "video", "audio", "code", "archive",
                  "other"]
    size: int
    path: str  # relative to the project dir
    digest: str = ""  # extracted text / description the agents read
    preview: str | None = None  # relative path of a thumbnail, if any
    meta: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    id: str = Field(default_factory=lambda: new_id("msg_"))
    role: Literal["user", "assistant", "system"]
    content: str
    attachments: list[str] = Field(default_factory=list)  # attachment ids
    ts: float = Field(default_factory=now)
    meta: dict[str, Any] = Field(default_factory=dict)


class Question(BaseModel):
    """A question an agent asks the user; shown as a notification in the UI."""

    id: str = Field(default_factory=lambda: new_id("q_"))
    asked_by: str  # agent name, e.g. "orchestrator", "planner", "dev:auth-api"
    stage: Stage
    text: str
    options: list[str] = Field(default_factory=list)
    blocking: bool = True  # False: work that doesn't depend on it carries on
    blocks: list[str] = Field(default_factory=list)  # task ids waiting on the answer
    context: str = ""
    kind: Literal["text", "secret"] = "text"  # secret: answered through the key endpoints, never in the answer text
    secret_name: str | None = None
    topic: str = ""  # e.g. "llm-provider": answers drive a follow-up flow (pocllm.py); the chat shows these inline
    answer: str | None = None
    asked_at: float = Field(default_factory=now)
    answered_at: float | None = None


class SecretRequirement(BaseModel):
    """A key the generated POC needs (e.g. its own OpenAI key). Only metadata: values live in the secret store."""

    name: str  # env var the POC reads, e.g. LLM_API_KEY
    service: str = ""  # e.g. OpenAI
    purpose: str = ""
    status: Literal["missing", "provided", "later"] = "missing"
    question_id: str | None = None
    hint: str = ""  # masked value, e.g. "sk-…a1b2" (never the value)


class Brief(BaseModel):
    """What the clarification stage hands to the rest of the pipeline."""

    title: str = "Untitled POC"
    one_liner: str = ""
    problem: str = ""
    users: str = ""
    core_features: list[str] = Field(default_factory=list)
    data_sources: list[str] = Field(default_factory=list)
    ui_style: str = ""
    tech_constraints: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)

    @field_validator("core_features", "data_sources", "tech_constraints", "success_criteria", "assumptions", mode="before")
    @classmethod
    def _listify(cls, v: Any) -> list[str]:
        # Small models often return a sentence where a list is expected.
        if v is None:
            return []
        if isinstance(v, str):
            parts = [s.strip(" -•\t") for s in v.replace(";", "\n").split("\n")]
            return [s for s in parts if s]
        if isinstance(v, list):
            return [x if isinstance(x, str) else json.dumps(x) for x in v]
        return [str(v)]

    @field_validator("title", "one_liner", "problem", "users", "ui_style", mode="before")
    @classmethod
    def _textify(cls, v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, list):
            return "; ".join(map(str, v))
        return str(v)


class AgentRun(BaseModel):
    """One subagent execution inside a round (survey, plan or develop)."""

    id: str = Field(default_factory=lambda: new_id("run_"))
    stage: Stage
    round: int
    name: str
    role: str
    task: str
    status: Literal["queued", "running", "waiting", "done", "failed"] = "queued"
    output: str = ""
    started_at: float | None = None
    ended_at: float | None = None
    steps: int = 0
    trail: list[str] = Field(default_factory=list)  # one short line per tool call (agents.py), newest last


class Project(BaseModel):
    id: str = Field(default_factory=lambda: new_id("poc_"))
    name: str = "New POC"
    name_locked: bool = False  # a person named it: the brief's title no longer renames it
    stage: Stage = Stage.INTAKE
    busy: bool = False
    status_line: str = ""  # the chat itself says what to do first; the stage bar shows only real progress
    created_at: float = Field(default_factory=now)
    updated_at: float = Field(default_factory=now)
    messages: list[Message] = Field(default_factory=list)
    attachments: list[Attachment] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    clarify_rounds: int = 0
    brief: Brief | None = None
    survey: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    runs: list[AgentRun] = Field(default_factory=list)
    deployment: dict[str, Any] | None = None
    secrets: list[SecretRequirement] = Field(default_factory=list)
    # Collaboration (auth.py): the user who created the POC and the colleagues it is shared with. A project without an
    # owner (created before login existed, or with POCMAKER_AUTH_REQUIRED=false) is visible to every logged-in user.
    owner: str | None = None
    members: list[str] = Field(default_factory=list)
    # Where the POC is published (gitpush.py): Bitbucket workspace/slug/url, change count and pull requests.
    repo: dict[str, Any] | None = None
    # The model the POC's own AI features use, chosen by the user in chat (pocllm.py): provider, base_url, model.
    poc_llm: dict[str, str] = Field(default_factory=dict)
    error: str | None = None


class Event(BaseModel):
    """Pushed to the UI over SSE."""

    type: str  # message | stage | status | question | answer | run | survey | plan | deployment | project | error
    project_id: str
    data: dict[str, Any] = Field(default_factory=dict)
    ts: float = Field(default_factory=now)
