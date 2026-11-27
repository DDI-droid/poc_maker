"""POC keys: asked from the user per project, stored outside the project, never PoC Studio's own key."""

import asyncio
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from pocmaker import config, secrets
from pocmaker.stages import deploy
from tests.test_core import FakeLLM

USER_KEY = "sk-user-project-key-1234567890abcd"
MAKER_KEY = "sk-pocmaker-own-key-should-never-leak"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", MAKER_KEY)  # PoC Studio's own key, as in the repo's .env
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as c:
        api.state["orch"].llm = FakeLLM()
        api.state["orch"].run = lambda pid, step: None
        yield c, api, tmp_path
    config.get_settings.cache_clear()


def _project_with_need(c, api):
    pid = c.post("/api/projects", json={}).json()["id"]
    p = api.state["store"].get(pid)
    secrets.register(api.state["orch"], p, [{"name": "LLM_API_KEY", "service": "OpenAI", "purpose": "invoice summaries"}],
                     asked_by="planner")
    return pid, p


def test_needed_key_raises_a_non_blocking_secret_question(client):
    c, api, _ = client
    pid, p = _project_with_need(c, api)
    q = [q for q in c.get(f"/api/projects/{pid}").json()["questions"] if q["kind"] == "secret"]
    assert len(q) == 1 and q[0]["secret_name"] == "LLM_API_KEY" and q[0]["blocking"] is False
    assert "now, or give it later" in q[0]["text"] and "OpenAI" in q[0]["text"]
    assert c.get(f"/api/projects/{pid}/secrets").json()[0]["status"] == "missing"


def test_key_is_stored_outside_the_project_and_never_returned(client):
    c, api, tmp = client
    pid, p = _project_with_need(c, api)
    r = c.put(f"/api/projects/{pid}/secrets/LLM_API_KEY", json={"value": USER_KEY})
    assert r.status_code == 200 and r.json()["status"] == "provided" and USER_KEY not in r.text
    store = tmp / "secrets" / f"{pid}.json"
    assert json.loads(store.read_text())["LLM_API_KEY"] == USER_KEY
    if os.name == "posix":  # Windows has no POSIX modes; NTFS ACLs of the user profile apply there
        assert stat.S_IMODE(os.stat(store).st_mode) == 0o600
    project_json = (tmp / "projects" / pid / "project.json").read_text()
    assert USER_KEY not in project_json  # not in questions, answers, messages or metadata
    assert USER_KEY not in c.get(f"/api/projects/{pid}").text
    assert USER_KEY not in c.get(f"/api/projects/{pid}/secrets").text
    for path in (f"/api/projects/{pid}/files/%2E%2E/%2E%2E/secrets/{pid}.json",
                 f"/api/projects/{pid}/files/..%2F..%2Fsecrets%2F{pid}.json", f"/api/projects/secrets/{pid}.json"):
        r = c.get(path)
        assert r.status_code == 404 and USER_KEY not in r.text, path
    q = next(q for q in c.get(f"/api/projects/{pid}").json()["questions"] if q["kind"] == "secret")
    assert q["answer"] and USER_KEY not in q["answer"]


def test_secret_questions_refuse_free_text_answers(client):
    c, api, _ = client
    pid, p = _project_with_need(c, api)
    qid = next(q.id for q in p.questions if q.kind == "secret")
    assert c.post(f"/api/projects/{pid}/questions/{qid}/answer", json={"answer": USER_KEY}).status_code == 400
    assert c.post(f"/api/projects/{pid}/secrets/LLM_API_KEY/later").json()["status"] == "later"


def test_poc_env_has_only_the_users_key_never_pocmakers(client, monkeypatch, tmp_path):
    c, api, _ = client
    pid, p = _project_with_need(c, api)
    assert "LLM_API_KEY" not in deploy._app_env(p)  # nothing supplied yet: no key at all
    c.put(f"/api/projects/{pid}/secrets/LLM_API_KEY", json={"value": USER_KEY})
    env = deploy._app_env(p)
    assert env["LLM_API_KEY"] == USER_KEY and MAKER_KEY not in env.values()

    # The no-Docker runner must not inherit PoC Studio's environment either.
    captured = {}

    async def fake_shell(cmd, cwd=None, env=None, **kw):
        captured.update(env=env, cmd=cmd)
        raise RuntimeError("stop here")

    async def fake_exec(*argv, cwd=None, env=None, **kw):  # the sandboxed path (bwrap ... sh -c <cmd>)
        captured.update(env=env, cmd=" ".join(argv))
        raise RuntimeError("stop here")

    async def fake_sh(*a, **k):
        return 0, ""

    monkeypatch.setattr(deploy.asyncio, "create_subprocess_shell", fake_shell)
    monkeypatch.setattr(deploy.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(deploy, "sh", fake_sh)
    ws = deploy.Workspace(tmp_path / "ws")
    with pytest.raises(RuntimeError):
        asyncio.run(deploy.deploy_process(api.state["orch"], p, ws, 8000, 9199))
    assert captured["env"]["LLM_API_KEY"] == USER_KEY
    assert MAKER_KEY not in captured["env"].values() and "OPENAI_API_KEY" not in captured["env"]
    assert "--host 127.0.0.1" in captured["cmd"]


def test_scan_finds_keys_the_plan_missed(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "pay.py").write_text(
        'import os\nK = os.getenv("STRIPE_SECRET_KEY")\nT = os.environ["SLACK_BOT_TOKEN"]\nP = os.environ.get("PORT", "8000")\n')
    assert secrets.scan_workspace(tmp_path) == {"STRIPE_SECRET_KEY", "SLACK_BOT_TOKEN"}


def test_keys_saved_during_a_redeploy_all_reach_the_running_poc(tmp_path, monkeypatch):
    """End to end through the API: the user saves key A (the live POC restarts) and, while that restart is still
    deploying, key B. The POC must end up running with both, never with PoC Studio's own key."""
    import time
    from types import SimpleNamespace as NS

    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", MAKER_KEY)
    config.get_settings.cache_clear()
    started: list[dict] = []

    async def fake_exec(*argv, env=None, **kw):
        started.append(dict(env or {}))
        return NS(pid=4242, returncode=0)

    async def fake_shell(cmd, env=None, **kw):
        return await fake_exec(cmd, env=env)

    async def slow_healthy(url, wait_s=90):
        await asyncio.sleep(0.4)  # a deploy takes a while: the second key arrives meanwhile
        return True

    async def no_docker():
        return False

    async def fake_sh(*a, **k):
        return 0, ""

    monkeypatch.setattr(deploy, "docker_available", no_docker)
    monkeypatch.setattr(deploy, "healthy", slow_healthy)
    monkeypatch.setattr(deploy, "sh", fake_sh)
    monkeypatch.setattr(deploy.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(deploy.asyncio, "create_subprocess_shell", fake_shell)
    from pocmaker import api

    with TestClient(api.app) as c:
        api.state["orch"].llm = FakeLLM()
        pid = c.post("/api/projects", json={}).json()["id"]
        p = api.state["store"].get(pid)
        secrets.register(api.state["orch"], p, [
            {"name": "LLM_API_KEY", "service": "OpenAI", "purpose": "summaries"},
            {"name": "MAPS_API_KEY", "service": "Maps", "purpose": "map view"}], asked_by="planner")
        p.deployment = {"mode": "process", "status": "running", "url": "http://127.0.0.1:9199", "port": 9199}
        api.state["store"].save(p)
        assert c.put(f"/api/projects/{pid}/secrets/LLM_API_KEY", json={"value": USER_KEY}).status_code == 200
        time.sleep(0.1)  # restart 1 is now deploying
        assert c.put(f"/api/projects/{pid}/secrets/MAPS_API_KEY", json={"value": "maps-user-key"}).status_code == 200
        deadline = time.time() + 10
        while len(started) < 2 and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.6)
        assert len(started) == 2  # the second save was queued behind the first restart, not dropped
        last = started[-1]
        assert last["LLM_API_KEY"] == USER_KEY and last["MAPS_API_KEY"] == "maps-user-key"
        for env in started:
            assert MAKER_KEY not in env.values() and "OPENAI_API_KEY" not in env
        assert api.state["store"].get(pid).deployment["status"] == "running"
    config.get_settings.cache_clear()
