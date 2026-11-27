"""Offline tests: no model server needed (the LLM is faked)."""

import io

import pytest
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image

from pocmaker.connectors import DummyDPAConnector
from pocmaker.ingest import classify, ingest
from pocmaker.llm import ChatResult, parse_json


class FakeLLM:
    def __init__(self, replies=None):
        self.replies = list(replies or [])

    def supports_vision(self, role):
        return True

    def describe(self):
        return {}

    async def health(self):
        return {"fake": {"ok": True}}

    async def chat(self, role, messages, **kw):
        return ChatResult(content="A login screen with a blue header.")

    async def complete_json(self, role, system, user, retries=2, **kw):
        return self.replies.pop(0)

    async def aclose(self):
        pass


def test_parse_json_variants():
    assert parse_json('<think>hmm</think>{"a": 1}') == {"a": 1}
    assert parse_json('Sure!\n```json\n{"a": 2}\n```') == {"a": 2}
    assert parse_json('blah {"a": {"b": 3}} trailing') == {"a": {"b": 3}}


def test_classify():
    assert classify("x.pdf", "") == "pdf"
    assert classify("deck.pptx", "") == "presentation"
    assert classify("clip.mp4", "") == "video"
    assert classify("a.PNG", "") == "image"
    assert classify("main.py", "") == "code"


async def test_ingest_docx_and_image(tmp_path):
    d = Document()
    d.add_paragraph("Invoice triage POC for finance ops")
    buf = io.BytesIO()
    d.save(buf)
    att = await ingest(FakeLLM(), tmp_path, "brief.docx", buf.getvalue())
    assert att.kind == "document" and "Invoice triage" in att.digest

    img = io.BytesIO()
    Image.new("RGB", (64, 64), "blue").save(img, "PNG")
    att = await ingest(FakeLLM(), tmp_path, "mock.png", img.getvalue())
    assert att.kind == "image" and "login screen" in att.digest and att.preview


async def test_dummy_connector_search():
    hits = await DummyDPAConnector().search("RAG chatbot over financial documents")
    assert hits and hits[0].id == "dpa-rag-starter"


def test_plan_normalise_waves_and_cycles():
    from pocmaker.stages.plan import normalise

    plan = normalise({"tasks": [
        {"id": "a", "title": "api"},
        {"id": "b", "depends_on": ["a", "ghost"]},
        {"id": "c", "depends_on": ["d"]},
        {"id": "d", "depends_on": ["c"]},  # cycle
        {"id": "a", "title": "duplicate id"},
    ]})
    by = {t["id"]: t for t in plan["tasks"]}
    assert by["b"]["depends_on"] == ["a"] and by["b"]["wave"] == 1
    assert by["a"]["wave"] == 0 and "ax" in by
    # The cycle is broken after the acyclic part is scheduled: one of c/d runs first, the other right after.
    assert abs(by["c"]["wave"] - by["d"]["wave"]) == 1
    assert plan["waves"] == max(t["wave"] for t in plan["tasks"]) + 1


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    from pocmaker import api, config

    config.get_settings.cache_clear()
    with TestClient(api.app) as c:
        yield c, api
    config.get_settings.cache_clear()


def test_clarify_then_brief(client):
    import time

    c, api = client
    fake = FakeLLM([
        {"action": "ask", "message": "Got it.", "questions": [{"q": "Who uses it?", "options": ["Analysts", "Clients"]}]},
        {"action": "ready", "message": "Building it.", "brief": {"title": "Invoice Triage", "core_features": ["upload"]}},
    ])
    api.state["orch"].llm = fake
    pid = c.post("/api/projects", json={}).json()["id"]
    c.post(f"/api/projects/{pid}/messages", data={"text": "An invoice triage tool"})
    for _ in range(50):
        p = c.get(f"/api/projects/{pid}").json()
        if not p["busy"] and len(p["messages"]) >= 2:
            break
        time.sleep(0.05)
    assert p["stage"] == "clarify" and p["messages"][-1]["meta"]["questions"][0]["options"] == ["Analysts", "Clients"]

    c.post(f"/api/projects/{pid}/messages", data={"text": "Analysts"})
    for _ in range(50):
        p = c.get(f"/api/projects/{pid}").json()
        if p["brief"]:
            break
        time.sleep(0.05)
    assert p["brief"]["title"] == "Invoice Triage" and p["name"] == "Invoice Triage"


def test_github_tools_follow_the_switch():
    from pocmaker.config import Settings
    from pocmaker.research import research_tools, security_tools

    assert Settings().github_enabled is False  # off by default until GitHub research is finished
    off = [t.name for t in research_tools([], github=False)] + [t.name for t in security_tools(github=False)]
    on = [t.name for t in research_tools([], github=True)] + [t.name for t in security_tools(github=True)]
    assert not any("github" in n for n in off)
    assert {"search_github", "github_repo"} <= set(on)
