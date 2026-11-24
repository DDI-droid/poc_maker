"""HTTP API + SSE event stream. Serves the built React UI from frontend/dist when present."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from . import auth, gitpush, secrets
from .auth import Actor
from .config import get_settings
from .llm import LLM, LLMError
from .orchestrator import Orchestrator, summary
from .store import EventBus, ProjectStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    llm = LLM()
    store, bus = ProjectStore(), EventBus()
    state.update(store=store, bus=bus, llm=llm, orch=Orchestrator(store, bus, llm),
                 auth=auth.AuthStore(get_settings().data_dir / "auth.db"))
    yield
    await llm.aclose()


app = FastAPI(title="PoC Studio", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])


def orch() -> Orchestrator:
    return state["orch"]


def project_or_404(pid: str):
    p = state["store"].get(pid)
    if p is None:
        raise HTTPException(404, "project not found")
    return p


# ---------- who is calling ----------

def current_actor(request: Request) -> Actor:
    """A user's agent (Bearer agent token), a logged-in user (session cookie), or, with login off, the local user."""
    store: auth.AuthStore = state["auth"]
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        agent = store.agent_actor(header[7:].strip())
        if agent is None:
            raise HTTPException(401, "invalid agent token")
        return agent
    user = store.session_user(request.cookies.get(auth.SESSION_COOKIE))
    if user is not None:
        return user
    if get_settings().auth_required:
        raise HTTPException(401, "log in first")
    return auth.LOCAL


def can_access(actor: Actor, p) -> bool:
    if not get_settings().auth_required or p.owner is None:
        return True
    return actor.user_id == p.owner or actor.user_id in p.members


def project_for(pid: str, actor: Actor):
    """The project, if this caller may see it (404 otherwise, so other people's POCs don't leak by id)."""
    p = project_or_404(pid)
    if not can_access(actor, p):
        raise HTTPException(404, "project not found")
    return p


class CreateProject(BaseModel):
    name: str | None = None


class RenameProject(BaseModel):
    name: str


class Answer(BaseModel):
    answer: str


@app.get("/api/health")
async def health():
    llm: LLM = state["llm"]
    from . import sandbox

    return {"ok": True, "roles": llm.describe(), "providers": await llm.health(), "sandbox": sandbox.describe(),
            "connectors": [c.describe() for c in orch().connectors], "publish": gitpush.describe(),
            "transcription": llm.can_transcribe()}


# ---------- voice input ----------

TRANSCRIBE_MAX_BYTES = 25 * 1024 * 1024  # OpenAI's upload limit for /audio/transcriptions


@app.post("/api/transcribe")
async def transcribe(file: UploadFile = File(...), actor: Actor = Depends(current_actor)):
    """Voice input for the chat composer: a recording in, its text out. The UI puts the text in the message box; it is
    never sent by itself."""
    if actor.kind == "agent":
        raise HTTPException(403, "voice input is for people, not agents")
    llm: LLM = state["llm"]
    if not llm.can_transcribe():
        raise HTTPException(501, "Voice input is not set up on this server (no 'transcribe' model in models.yaml).")
    audio = await file.read(TRANSCRIBE_MAX_BYTES + 1)
    if len(audio) > TRANSCRIBE_MAX_BYTES:
        raise HTTPException(413, "Recording too large: the limit is 25 MB.")
    if not audio:
        raise HTTPException(400, "The recording is empty.")
    try:
        text = await llm.transcribe(audio, file.filename or "speech.webm", file.content_type or "audio/webm")
    except LLMError as e:
        raise HTTPException(502, f"Transcription failed: {e}.")
    return {"text": text}


# ---------- login ----------

class Credentials(BaseModel):
    email: str
    password: str
    name: str = ""


def _start_session(response: Response, user: Actor) -> dict:
    token = state["auth"].create_session(user.user_id)
    response.set_cookie(auth.SESSION_COOKIE, token, httponly=True, samesite="lax", secure=get_settings().secure_cookies,
                        max_age=auth.SESSION_TTL_S, path="/")
    return {"user": {"id": user.user_id, "name": user.name, "email": user.email}}


@app.get("/api/auth/me")
def me(request: Request):
    """Who the browser is logged in as (null when logged out) and whether login is required."""
    s = get_settings()
    u = state["auth"].session_user(request.cookies.get(auth.SESSION_COOKIE))
    return {"auth_required": s.auth_required, "allow_signup": s.allow_signup,
            "user": {"id": u.user_id, "name": u.name, "email": u.email} if u else None}


@app.post("/api/auth/register")
def register(body: Credentials, response: Response):
    if not get_settings().allow_signup:
        raise HTTPException(403, "sign-up is closed: ask an admin for an account")
    try:
        user = state["auth"].create_user(body.email, body.name, body.password)
    except auth.AuthError as e:
        raise HTTPException(422, str(e))
    return _start_session(response, user)


@app.post("/api/auth/login")
def login(body: Credentials, response: Response):
    try:
        user = state["auth"].authenticate(body.email, body.password)
    except auth.AuthError as e:
        raise HTTPException(401, str(e))
    return _start_session(response, user)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    state["auth"].end_session(request.cookies.get(auth.SESSION_COOKIE))
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return {"ok": True}


# ---------- my agents (personal agent tokens) ----------

class AgentTokenRequest(BaseModel):
    name: str = "my agent"


def _person(actor: Actor) -> Actor:
    if actor.kind == "agent" or actor.user_id == auth.LOCAL_USER:
        raise HTTPException(403, "log in as a person to manage agents")
    return actor


@app.get("/api/me/agents")
def my_agents(actor: Actor = Depends(current_actor)):
    return state["auth"].agent_tokens(_person(actor).user_id)


@app.post("/api/me/agents")
def add_my_agent(body: AgentTokenRequest, actor: Actor = Depends(current_actor)):
    """A token for the user's own agent (e.g. a Claude Code session). Shown once; stored hashed."""
    token, row = state["auth"].create_agent_token(_person(actor).user_id, body.name)
    return {**row, "token": token}


@app.delete("/api/me/agents/{token_id}")
def remove_my_agent(token_id: str, actor: Actor = Depends(current_actor)):
    if not state["auth"].revoke_agent_token(_person(actor).user_id, token_id):
        raise HTTPException(404, "no such agent")
    return {"ok": True}


# ---------- people on a POC ----------

class AddMember(BaseModel):
    email: str


def _people(p) -> list[dict]:
    out = []
    for uid, role in [(p.owner, "owner")] + [(m, "member") for m in p.members]:
        u = state["auth"].user(uid) if uid else None
        if u:
            out.append({"id": u.user_id, "name": u.name, "email": u.email, "role": role})
    return out


@app.get("/api/projects/{pid}/members")
def list_members(pid: str, actor: Actor = Depends(current_actor)):
    return _people(project_for(pid, actor))


@app.post("/api/projects/{pid}/members")
def add_member(pid: str, body: AddMember, actor: Actor = Depends(current_actor)):
    """Share the POC with a colleague: they see the same chat and can ask its agent for changes (so can their agents)."""
    p = project_for(pid, actor)
    if actor.kind == "agent":
        raise HTTPException(403, "only people can share a POC")
    user = state["auth"].user_by_email(body.email)
    if user is None:
        raise HTTPException(404, "no account with that email: ask them to sign up first")
    if p.owner is None and actor.user_id != auth.LOCAL_USER:
        p.owner = actor.user_id  # an unowned POC belongs to whoever shares it first
    if user.user_id != p.owner and user.user_id not in p.members:
        p.members.append(user.user_id)
        orch().say(p, f"{actor.display} added {user.name} to this POC.", kind="people")
    state["store"].save(p)
    state["bus"].publish(pid, "project", members=_people(p))
    return _people(p)


@app.delete("/api/projects/{pid}/members/{user_id}")
def remove_member(pid: str, user_id: str, actor: Actor = Depends(current_actor)):
    p = project_for(pid, actor)
    if actor.kind == "agent":
        raise HTTPException(403, "only people can change who is on a POC")
    if actor.user_id not in (p.owner, user_id):  # the owner removes anyone; members can leave
        raise HTTPException(403, "only the owner can remove people")
    if user_id in p.members:
        p.members.remove(user_id)
        state["store"].save(p)
        state["bus"].publish(pid, "project", members=_people(p))
    return _people(p)


@app.get("/api/projects")
def list_projects(actor: Actor = Depends(current_actor)):
    return [summary(p) for p in state["store"].list() if can_access(actor, p)]


@app.post("/api/projects")
def create_project(body: CreateProject, actor: Actor = Depends(current_actor)):
    if actor.kind == "agent":
        raise HTTPException(403, "agents can post in a shared POC but not create one")
    p = state["store"].create(body.name)
    if actor.user_id != auth.LOCAL_USER:
        p.owner = actor.user_id
        state["store"].save(p)
    return p.model_dump()


@app.get("/api/projects/{pid}")
def get_project(pid: str, actor: Actor = Depends(current_actor)):
    return project_for(pid, actor).model_dump()


@app.patch("/api/projects/{pid}")
def rename_project(pid: str, body: RenameProject, actor: Actor = Depends(current_actor)):
    """Rename the channel (owner or members). The brief's title won't rename it afterwards."""
    p = project_for(pid, actor)
    if actor.kind == "agent":
        raise HTTPException(403, "only people can rename a POC")
    name = " ".join(body.name.split())[:80]
    if not name:
        raise HTTPException(422, "the name can't be empty")
    if name != p.name:
        p.name, p.name_locked = name, True
        orch().say(p, f"{actor.display} renamed this channel to **{name}**.", kind="people")
        state["store"].save(p)
        state["bus"].publish(pid, "project", name=name)
    return summary(p)


@app.delete("/api/projects/{pid}")
async def delete_project(pid: str, actor: Actor = Depends(current_actor)):
    p = project_for(pid, actor)
    if actor.kind == "agent":
        raise HTTPException(403, "agents can read and post, not delete a POC")
    if p.owner is not None and actor.user_id != p.owner:
        raise HTTPException(403, "only the owner can delete this POC")
    if p.owner is None and get_settings().auth_required:
        # Made before login was turned on: nobody owns it, so any account could otherwise delete it.
        raise HTTPException(403, "this POC has no owner yet: share it with someone first (that makes you its owner)")
    orch().cancel(pid)  # stop its pipeline and its agents (they kept building, deploying and publishing after a delete)
    from .stages import deploy

    await deploy.stop(p)  # and the running POC itself (docker --restart unless-stopped outlived the delete)
    state["store"].delete(pid)
    secrets.delete_project(pid)
    return {"ok": True}


@app.post("/api/projects/{pid}/messages")
async def post_message(pid: str, text: str = Form(""), files: list[UploadFile] = File(default=[]),
                       actor: Actor = Depends(current_actor)):
    project_for(pid, actor)
    if not text.strip() and not files:
        raise HTTPException(400, "empty message")
    payload = [(f.filename or "upload", await f.read(), f.content_type) for f in files]
    atts = await orch().add_files(pid, payload) if payload else []
    top = [a.id for a in atts if "archive" not in a.meta]  # a zip shows as one chip; its members are in Files
    author = actor.author() if actor.user_id != auth.LOCAL_USER else None
    msg = await orch().user_message(pid, text.strip() or "(see attachments)", top, author=author)
    return {"message": msg.model_dump(), "attachments": [a.model_dump() for a in atts]}


@app.post("/api/projects/{pid}/resume")
async def resume(pid: str, actor: Actor = Depends(current_actor)):
    """Re-run the pipeline from the project's current stage (after a failure, a restart, or a new stage shipping)."""
    p = project_for(pid, actor)
    if p.brief is None:
        raise HTTPException(409, "no brief yet: finish the clarification first")
    p.error = None
    orch().run(pid, orch().advance)
    return {"ok": True, "stage": p.stage.value}


@app.post("/api/projects/{pid}/questions/{qid}/answer")
async def answer(pid: str, qid: str, body: Answer, actor: Actor = Depends(current_actor)):  # async: resolves futures
    p = project_for(pid, actor)
    q = next((x for x in p.questions if x.id == qid), None)
    if q is not None and q.kind == "secret":
        # Keys never travel as answer text (answers are stored and shown to agents): use the key endpoints.
        raise HTTPException(400, "This question takes a key: use PUT /secrets/{name} or POST /secrets/{name}/later")
    fresh = q is not None and q.answer is None
    try:
        answered = orch().answer_question(pid, qid, body.answer)
    except KeyError:
        raise HTTPException(404, "question not found")
    if fresh and answered.topic.startswith("llm-"):  # the POC's model choice: the next step of the chat flow
        from . import pocllm

        await pocllm.on_answer(orch(), p, answered)
    elif fresh and answered.topic == "docs-offer":  # documentation for the live POC
        from . import docs

        await docs.on_answer(orch(), p, answered)
    elif fresh and answered.topic == "git-merge":  # merge a change's pull request into main
        from . import gitpush

        await gitpush.on_answer(orch(), p, answered)
    return answered.model_dump()


class SecretValue(BaseModel):
    value: str


@app.get("/api/projects/{pid}/secrets")
def list_secrets(pid: str, actor: Actor = Depends(current_actor)):
    """Keys this POC needs: metadata only (name, service, purpose, status, masked hint). Values are never returned."""
    return [s.model_dump() for s in project_for(pid, actor).secrets]


@app.put("/api/projects/{pid}/secrets/{name}")
async def put_secret(pid: str, name: str, body: SecretValue, actor: Actor = Depends(current_actor)):
    p = project_for(pid, actor)
    if actor.kind == "agent":
        raise HTTPException(403, "keys are entered by people, not agents")
    try:
        req = secrets.set_value(orch(), p, name.upper(), body.value)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _redeploy_if_live(p)
    return req.model_dump()


@app.post("/api/projects/{pid}/secrets/{name}/later")
async def secret_later(pid: str, name: str, actor: Actor = Depends(current_actor)):
    p = project_for(pid, actor)
    try:
        return secrets.later(orch(), p, name.upper()).model_dump()
    except KeyError:
        raise HTTPException(404, "unknown key")


@app.delete("/api/projects/{pid}/secrets/{name}")
async def delete_secret(pid: str, name: str, actor: Actor = Depends(current_actor)):
    p = project_for(pid, actor)
    if actor.kind == "agent":
        raise HTTPException(403, "keys are managed by people, not agents")
    secrets.remove(orch(), p, name.upper())
    _redeploy_if_live(p)
    return {"ok": True}


def _redeploy_if_live(p) -> None:
    """A running POC gets new keys by restarting with them (only this project's keys)."""
    from .stages import develop

    if (p.deployment or {}).get("status") == "running" and develop.deployable(p):
        from .stages import deploy

        async def restart(proj):
            orch().status(proj, "Restarting the POC with your updated keys...")
            await deploy.run(orch(), proj)

        orch().run(p.id, restart)


@app.get("/api/projects/{pid}/files/{path:path}")
def project_file(pid: str, path: str, actor: Actor = Depends(current_actor)):
    """Uploads, thumbnails, plan renders. Confined to the project directory."""
    project_for(pid, actor)
    root = state["store"].dir(pid).resolve()
    f = (root / path).resolve()
    if not f.is_relative_to(root) or not f.is_file():
        raise HTTPException(404)
    headers = {"X-Content-Type-Options": "nosniff"}
    if f.suffix.lower() != ".pdf":  # Chrome's PDF viewer doesn't render under a sandbox policy; PDFs carry no script
        # No scripts, forms or popups; same-origin kept so a doc page's screenshots still load with the login cookie.
        headers["Content-Security-Policy"] = "sandbox allow-same-origin"
    return FileResponse(f, headers=headers)


@app.get("/api/projects/{pid}/events")
async def events(pid: str, actor: Actor = Depends(current_actor)):
    project_for(pid, actor)
    bus: EventBus = state["bus"]

    async def gen():
        yield {"event": "hello", "data": json.dumps({"project_id": pid})}
        async for ev in bus.subscribe(pid):
            yield {"event": ev.type, "data": ev.model_dump_json()}

    return EventSourceResponse(gen(), ping=15)


dist: Path = get_settings().frontend_dist
if dist.is_dir():
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):  # unknown API routes get a JSON 404, never the HTML page
            raise HTTPException(404, "not found")
        f = (dist / path).resolve()
        if path and f.is_file() and f.is_relative_to(dist.resolve()):
            return FileResponse(f)
        return FileResponse(dist / "index.html")


def main() -> None:
    import uvicorn

    s = get_settings()
    uvicorn.run("pocmaker.api:app", host=s.host, port=s.port, reload=False)
