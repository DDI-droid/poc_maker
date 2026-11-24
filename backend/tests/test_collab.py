"""Login and collaboration: each POC belongs to its owner and the colleagues it is shared with; their personal agents can
read the thread and post into it."""

import pytest
from fastapi.testclient import TestClient

from pocmaker import config
from tests.test_core import FakeLLM


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("POCMAKER_AUTH_REQUIRED", "true")
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as anshul:
        api.state["orch"].llm = FakeLLM()
        api.state["orch"].run = lambda pid, step: None  # no pipeline: these tests are about who sees and says what
        lokesh, stranger = TestClient(api.app), TestClient(api.app)
        yield api, anshul, lokesh, stranger
    config.get_settings.cache_clear()


def _signup(c, email, name):
    r = c.post("/api/auth/register", json={"email": email, "name": name, "password": "correct horse 1"})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def test_login_is_required_and_sessions_work(app):
    api, anshul, *_ = app
    assert anshul.get("/api/projects").status_code == 401
    assert anshul.get("/api/auth/me").json() == {"auth_required": True, "allow_signup": True, "user": None}
    _signup(anshul, "anshul@dpa.test", "Anshul")
    assert anshul.get("/api/auth/me").json()["user"]["name"] == "Anshul"
    assert anshul.get("/api/projects").json() == []
    anshul.post("/api/auth/logout")
    assert anshul.get("/api/projects").status_code == 401
    bad = anshul.post("/api/auth/login", json={"email": "anshul@dpa.test", "password": "wrong password"})
    assert bad.status_code == 401
    assert anshul.post("/api/auth/login", json={"email": "ANSHUL@dpa.test", "password": "correct horse 1"}).status_code == 200
    assert anshul.post("/api/auth/register", json={"email": "x@dpa.test", "password": "short"}).status_code == 422


def test_a_poc_is_private_until_shared_then_everyone_sees_the_same_chat(app):
    api, anshul, lokesh, stranger = app
    _signup(anshul, "anshul@dpa.test", "Anshul")
    _signup(lokesh, "lokesh@dpa.test", "Lokesh")
    _signup(stranger, "someone@dpa.test", "Someone")
    pid = anshul.post("/api/projects", json={"name": "Invoice Tracker"}).json()["id"]
    assert lokesh.get("/api/projects").json() == [] and lokesh.get(f"/api/projects/{pid}").status_code == 404
    assert lokesh.post(f"/api/projects/{pid}/messages", data={"text": "hi"}).status_code == 404

    people = anshul.post(f"/api/projects/{pid}/members", json={"email": "lokesh@dpa.test"}).json()
    assert [(x["name"], x["role"]) for x in people] == [("Anshul", "owner"), ("Lokesh", "member")]
    assert [x["id"] for x in lokesh.get("/api/projects").json()] == [pid]
    lokesh.post(f"/api/projects/{pid}/messages", data={"text": "Add a vendor filter too"})
    msgs = anshul.get(f"/api/projects/{pid}").json()["messages"]
    assert msgs[-1]["content"] == "Add a vendor filter too" and msgs[-1]["meta"]["author"]["name"] == "Lokesh"
    assert any("Anshul added Lokesh" in m["content"] for m in msgs)
    assert stranger.get(f"/api/projects/{pid}").status_code == 404  # still private to the two of them
    assert lokesh.delete(f"/api/projects/{pid}").status_code == 403  # only the owner deletes
    assert anshul.post(f"/api/projects/{pid}/members", json={"email": "nobody@dpa.test"}).status_code == 404


def test_my_agent_can_read_and_post_in_a_shared_poc_but_not_more(app):
    api, anshul, lokesh, stranger = app
    _signup(anshul, "anshul@dpa.test", "Anshul")
    _signup(lokesh, "lokesh@dpa.test", "Lokesh")
    pid = anshul.post("/api/projects", json={"name": "t"}).json()["id"]
    anshul.post(f"/api/projects/{pid}/members", json={"email": "lokesh@dpa.test"})
    made = lokesh.post("/api/me/agents", json={"name": "claude-code"}).json()
    token = made["token"]
    assert token.startswith("pmat_") and [a["name"] for a in lokesh.get("/api/me/agents").json()] == ["claude-code"]
    assert "token" not in lokesh.get("/api/me/agents").json()[0]  # shown once, stored hashed
    bot = TestClient(api.app, headers={"Authorization": f"Bearer {token}"})
    assert bot.get(f"/api/projects/{pid}").status_code == 200
    bot.post(f"/api/projects/{pid}/messages", data={"text": "Lokesh wants CSV export by vendor"})
    last = anshul.get(f"/api/projects/{pid}").json()["messages"][-1]
    assert last["meta"]["author"] == {"id": made and last["meta"]["author"]["id"], "name": "Lokesh's agent (claude-code)",
                                      "kind": "agent"}
    assert bot.post("/api/projects", json={}).status_code == 403
    assert bot.put(f"/api/projects/{pid}/secrets/LLM_API_KEY", json={"value": "x"}).status_code == 403
    assert bot.post(f"/api/projects/{pid}/members", json={"email": "anshul@dpa.test"}).status_code == 403
    assert bot.get("/api/me/agents").status_code == 403
    other = anshul.post("/api/projects", json={"name": "private"}).json()["id"]
    assert bot.get(f"/api/projects/{other}").status_code == 404  # only POCs its person can see
    lokesh.delete(f"/api/me/agents/{made['id']}")
    assert bot.get(f"/api/projects/{pid}").status_code == 401


def test_without_login_everything_works_as_before(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("POCMAKER_AUTH_REQUIRED", "false")  # explicit: a deployment .env may turn it on
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as c:
        api.state["orch"].run = lambda pid, step: None
        pid = c.post("/api/projects", json={}).json()["id"]
        c.post(f"/api/projects/{pid}/messages", data={"text": "hello"})
        assert [x["id"] for x in c.get("/api/projects").json()] == [pid]
        assert "author" not in c.get(f"/api/projects/{pid}").json()["messages"][-1]["meta"]
    config.get_settings.cache_clear()
