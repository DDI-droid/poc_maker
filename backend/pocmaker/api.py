"""HTTP API + SSE event stream. Serves the built React UI from frontend/dist when present."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from . import secrets
from .config import get_settings
from .llm import LLM
from .orchestrator import Orchestrator, summary
from .store import EventBus, ProjectStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    llm = LLM()
    store, bus = ProjectStore(), EventBus()
    state.update(store=store, bus=bus, llm=llm, orch=Orchestrator(store, bus, llm))
    yield
    await llm.aclose()


app = FastAPI(title="POC Maker", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])


def orch() -> Orchestrator:
    return state["orch"]


def project_or_404(pid: str):
    p = state["store"].get(pid)
    if p is None:
        raise HTTPException(404, "project not found")
    return p


class CreateProject(BaseModel):
    name: str | None = None


class Answer(BaseModel):
    answer: str


@app.get("/api/health")
async def health():
    llm: LLM = state["llm"]
    from . import sandbox

    return {"ok": True, "roles": llm.describe(), "providers": await llm.health(), "sandbox": sandbox.describe(),
            "connectors": [c.describe() for c in orch().connectors]}


@app.get("/api/projects")
def list_projects():
    return [summary(p) for p in state["store"].list()]


@app.post("/api/projects")
def create_project(body: CreateProject):
    return state["store"].create(body.name).model_dump()


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return project_or_404(pid).model_dump()


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    project_or_404(pid)
    state["store"].delete(pid)
    secrets.delete_project(pid)
    return {"ok": True}


@app.post("/api/projects/{pid}/messages")
async def post_message(pid: str, text: str = Form(""), files: list[UploadFile] = File(default=[])):
    project_or_404(pid)
    if not text.strip() and not files:
        raise HTTPException(400, "empty message")
    payload = [(f.filename or "upload", await f.read(), f.content_type) for f in files]
    atts = await orch().add_files(pid, payload) if payload else []
    top = [a.id for a in atts if "archive" not in a.meta]  # a zip shows as one chip; its members are in Files
    msg = await orch().user_message(pid, text.strip() or "(see attachments)", top)
    return {"message": msg.model_dump(), "attachments": [a.model_dump() for a in atts]}


@app.post("/api/projects/{pid}/resume")
async def resume(pid: str):
    """Re-run the pipeline from the project's current stage (after a failure, a restart, or a new stage shipping)."""
    p = project_or_404(pid)
    if p.brief is None:
        raise HTTPException(409, "no brief yet: finish the clarification first")
    p.error = None
    orch().run(pid, orch().advance)
    return {"ok": True, "stage": p.stage.value}


@app.post("/api/projects/{pid}/questions/{qid}/answer")
async def answer(pid: str, qid: str, body: Answer):  # async: resolves futures on the event loop
    p = project_or_404(pid)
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
    return answered.model_dump()


class SecretValue(BaseModel):
    value: str


@app.get("/api/projects/{pid}/secrets")
def list_secrets(pid: str):
    """Keys this POC needs: metadata only (name, service, purpose, status, masked hint). Values are never returned."""
    return [s.model_dump() for s in project_or_404(pid).secrets]


@app.put("/api/projects/{pid}/secrets/{name}")
async def put_secret(pid: str, name: str, body: SecretValue):
    p = project_or_404(pid)
    try:
        req = secrets.set_value(orch(), p, name.upper(), body.value)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _redeploy_if_live(p)
    return req.model_dump()


@app.post("/api/projects/{pid}/secrets/{name}/later")
async def secret_later(pid: str, name: str):
    p = project_or_404(pid)
    try:
        return secrets.later(orch(), p, name.upper()).model_dump()
    except KeyError:
        raise HTTPException(404, "unknown key")


@app.delete("/api/projects/{pid}/secrets/{name}")
async def delete_secret(pid: str, name: str):
    p = project_or_404(pid)
    secrets.remove(orch(), p, name.upper())
    _redeploy_if_live(p)
    return {"ok": True}


def _redeploy_if_live(p) -> None:
    """A running POC gets new keys by restarting with them (only this project's keys)."""
    if (p.deployment or {}).get("status") == "running":
        from .stages import deploy

        async def restart(proj):
            orch().status(proj, "Restarting the POC with your updated keys...")
            await deploy.run(orch(), proj)

        orch().run(p.id, restart)


@app.get("/api/projects/{pid}/files/{path:path}")
def project_file(pid: str, path: str):
    """Uploads, thumbnails, plan renders. Confined to the project directory."""
    project_or_404(pid)
    root = state["store"].dir(pid).resolve()
    f = (root / path).resolve()
    if not f.is_relative_to(root) or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f)


@app.get("/api/projects/{pid}/events")
async def events(pid: str):
    project_or_404(pid)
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
