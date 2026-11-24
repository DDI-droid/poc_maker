"""Fixes from the pre-demo review (24 Nov 2026): change requests that add fields, the "merge" command, agent token
limits, safe file serving, Bitbucket retries and token hygiene, context compaction and the no-AI check."""

import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient

from pocmaker import agents, config, gitpush
from pocmaker.domain import Message
from pocmaker.stages import live
from pocmaker.stages.develop import as_fields, merge_contracts
from pocmaker.stages.live import MERGE_CMD
from pocmaker.stages.plan import NO_AI, uses_ai
from tests.test_core import FakeLLM
from tests.test_gitpush import REAL_CLIENT, TOKEN, setup  # noqa: F401  (fixture)


# ---------- change requests ----------

def test_a_change_that_adds_fields_as_a_list_extends_the_entity():
    plan = {"contracts": {"entities": [{"name": "Invoice", "fields": {"id": "str"}}]}}
    n = merge_contracts(plan, {"entities": [{"name": "Invoice", "fields": [{"name": "due_date", "type": "date"}, "paid"]}]})
    assert n == 1
    assert plan["contracts"]["entities"][0]["fields"] == {"id": "str", "due_date": "date", "paid": ""}


def test_odd_field_shapes_never_crash():
    assert as_fields(None) == {} and as_fields("due_date") == {} and as_fields([1, None, {"type": "x"}]) == {}
    plan = {"contracts": {"entities": [{"name": "Invoice", "fields": ["id"]}]}}
    assert merge_contracts(plan, {"entities": [{"name": "Invoice", "fields": "oops"}]}) == 0


# ---------- "merge it" ----------

@pytest.mark.parametrize("text", ["merge it", "Merge it.", "please merge the PR", "ok go ahead and merge",
                                  "merge into main", "yes, merge", "looks good, merge it", "lgtm merge", "Merge!"])
def test_merge_commands(text):
    assert MERGE_CMD.match(text)


@pytest.mark.parametrize("text", ["don't merge it yet", "merge duplicate vendors into one row",
                                  "can you merge the two charts into one", "not now", "do not merge"])
def test_text_that_only_mentions_merging_is_not_a_command(text):
    assert not MERGE_CMD.match(text)


async def test_a_change_request_mentioning_merge_is_built_not_merged(setup, monkeypatch):  # noqa: F811
    orch, p, ws, remote, calls = setup
    await gitpush.publish(orch, p)
    (ws / "app/main.py").write_text("app = 3\n", encoding="utf-8")
    await gitpush.publish(orch, p, title="Bar chart")
    absorbed = []

    async def fake_absorb(orch_, p_, msgs, needs, extra):
        absorbed.extend(msgs)
        return 0

    monkeypatch.setattr(live.develop, "_absorb", fake_absorb)
    p.deployment = {"status": "running"}
    p.messages.append(Message(role="user", content="merge duplicate vendors into one row"))
    await live.change(orch, p)
    assert not any(c[1].endswith("/merge") for c in calls)
    assert absorbed == ["merge duplicate vendors into one row"]


# ---------- AI detection ----------

@pytest.mark.parametrize("ai", ["Not applicable", "Not required", "Nothing", "none", "N/A", "-", ""])
def test_no_ai_answers(ai):
    assert NO_AI.match(ai) and not uses_ai({"stack": {"ai": ai}})


def test_ai_answers_and_odd_stacks():
    assert uses_ai({"stack": {"ai": "OpenAI-compatible model for summaries"}})
    assert uses_ai({"stack": "fastapi + react"}) is False


# ---------- context compaction ----------

def test_compact_reports_whether_it_removed_anything():
    small = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}]
    assert agents._compact(small) is False
    big = small + [{"role": "tool", "tool_call_id": str(i), "content": "x" * 50_000} for i in range(12)]
    assert agents._compact(big) is True


# ---------- Bitbucket ----------

async def test_a_failed_first_push_is_retried_on_the_same_repo(setup, monkeypatch):  # noqa: F811
    orch, p, ws, remote, calls = setup
    created = set()

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path, {}, ""))
        if req.method == "POST" and req.url.path.count("/") == 4:  # /2.0/repositories/<ws>/<slug>
            if req.url.path in created:
                return httpx.Response(400, json={"error": {"message": "Repository with this Slug and Owner already exists."}})
            created.add(req.url.path)
        return httpx.Response(200, json={"links": {"html": {"href": "https://bitbucket.org/dpa/repo"}}})

    monkeypatch.setattr(gitpush.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler)))
    real_remote = gitpush.Publisher.remote_url
    monkeypatch.setattr(gitpush.Publisher, "remote_url", lambda self, slug: "/nonexistent/remote.git")
    await gitpush.publish(orch, p)  # the push fails (network drop)
    assert p.repo is None and p.messages[-1].meta.get("error")
    monkeypatch.setattr(gitpush.Publisher, "remote_url", lambda self, slug: str(remote))
    await gitpush.publish(orch, p)  # Bitbucket says "already exists": reuse it
    assert p.repo and p.repo["url"] == "https://bitbucket.org/dpa/repo"
    del real_remote


def test_the_git_token_is_never_on_the_command_line(setup, monkeypatch):  # noqa: F811
    orch, p, ws, remote, calls = setup
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env") or {}
        raise subprocess.TimeoutExpired(cmd, 300)

    pub = gitpush.Publisher(orch, p)
    monkeypatch.setattr(gitpush.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError) as e:
        pub.git("push", "-q", "x", "HEAD:refs/heads/main", auth=True)
    header = gitpush._git_auth()
    assert header and header not in " ".join(seen["cmd"]) and header not in str(e.value)
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "http.extraHeader" and header in seen["env"]["GIT_CONFIG_VALUE_0"]
    assert "timed out" in str(e.value)


# ---------- login: agent tokens, unowned POCs, file serving, sign-up race ----------

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("POCMAKER_AUTH_REQUIRED", "true")
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as anshul:
        api.state["orch"].llm = FakeLLM()
        api.state["orch"].run = lambda pid, step: None
        yield api, anshul
    config.get_settings.cache_clear()


def _signup(c, email, name):
    r = c.post("/api/auth/register", json={"email": email, "name": name, "password": "correct horse 1"})
    assert r.status_code == 200, r.text


def test_an_agent_token_cannot_delete_or_remove_people_or_keys(app):
    api, anshul = app
    _signup(anshul, "anshul@dpa.test", "Anshul")
    pid = anshul.post("/api/projects", json={"name": "Invoice Tracker"}).json()["id"]
    token = anshul.post("/api/me/agents", json={"name": "claude-code"}).json()["token"]
    bot = TestClient(api.app, headers={"Authorization": f"Bearer {token}"})
    assert bot.get(f"/api/projects/{pid}").status_code == 200
    assert bot.delete(f"/api/projects/{pid}").status_code == 403
    assert bot.delete(f"/api/projects/{pid}/members/u_x").status_code == 403
    assert bot.delete(f"/api/projects/{pid}/secrets/OPENAI_API_KEY").status_code == 403
    assert anshul.get(f"/api/projects/{pid}").status_code == 200


def test_an_unowned_poc_cannot_be_deleted_by_any_account(app):
    api, anshul = app
    old = api.state["store"].create("Made before login")  # no owner
    _signup(anshul, "anshul@dpa.test", "Anshul")
    assert anshul.delete(f"/api/projects/{old.id}").status_code == 403
    assert anshul.get(f"/api/projects/{old.id}").status_code == 200


def test_uploaded_html_is_served_without_script(app):
    api, anshul = app
    _signup(anshul, "anshul@dpa.test", "Anshul")
    pid = anshul.post("/api/projects", json={"name": "Invoice Tracker"}).json()["id"]
    d = api.state["store"].dir(pid) / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    (d / "x.html").write_text("<script>fetch('/api/me/agents',{method:'POST'})</script>", encoding="utf-8")
    (d / "a.pdf").write_bytes(b"%PDF-1.4")
    r = anshul.get(f"/api/projects/{pid}/files/uploads/x.html")
    assert r.status_code == 200 and r.headers["content-security-policy"].startswith("sandbox")
    assert r.headers["x-content-type-options"] == "nosniff"
    pdf = anshul.get(f"/api/projects/{pid}/files/uploads/a.pdf")
    assert "content-security-policy" not in pdf.headers and pdf.headers["x-content-type-options"] == "nosniff"


def test_the_same_email_twice_is_a_clear_error_not_a_crash(app):
    api, anshul = app
    store = api.state["auth"]
    store.create_user("a@dpa.test", "A", "correct horse 1")
    real_q = store._q

    def racing_q(sql, args=()):  # the "already exists" check ran before the other sign-up inserted
        if sql.startswith("SELECT 1 FROM users"):
            return []
        return real_q(sql, args)

    store._q = racing_q
    try:
        with pytest.raises(Exception) as e:
            store.create_user("a@dpa.test", "A", "correct horse 1")
        assert "already exists" in str(e.value)
    finally:
        store._q = real_q


async def test_try_again_after_a_broken_change_repairs_instead_of_deploying(setup, monkeypatch):  # noqa: F811
    orch, p, ws, remote, calls = setup
    p.plan = {"tasks": [], "integration": {"build_ok": False}}
    p.deployment = {"status": "running"}
    did = []

    async def no_tasks(*a):
        return 0

    async def repair(orch_, p_):
        did.append("develop")
        p_.plan["integration"]["build_ok"] = True

    async def deploy_run(orch_, p_):
        did.append("deploy")

    monkeypatch.setattr(live.develop, "_absorb", no_tasks)
    monkeypatch.setattr(live.develop, "run", repair)
    monkeypatch.setattr(live.deploy, "run", deploy_run)
    monkeypatch.setattr(live.gitpush, "publish", lambda *a, **k: _noop())
    p.messages.append(Message(role="user", content="try again"))
    await live.change(orch, p)
    assert did == ["develop", "deploy"]  # repaired first, deployed only once the build works


async def _noop():
    return None


def test_people_rename_a_channel_and_the_brief_keeps_their_name(app):
    api, anshul = app
    _signup(anshul, "anshul@dpa.test", "Anshul")
    pid = anshul.post("/api/projects", json={}).json()["id"]
    r = anshul.patch(f"/api/projects/{pid}", json={"name": "  Brand   Pulse "})
    assert r.status_code == 200 and r.json()["name"] == "Brand Pulse"
    p = api.state["store"].get(pid)
    assert p.name_locked and "renamed this channel to **Brand Pulse**" in p.messages[-1].content
    assert anshul.patch(f"/api/projects/{pid}", json={"name": "   "}).status_code == 422
    token = anshul.post("/api/me/agents", json={"name": "claude-code"}).json()["token"]
    bot = TestClient(api.app, headers={"Authorization": f"Bearer {token}"})
    assert bot.patch(f"/api/projects/{pid}", json={"name": "Hijacked"}).status_code == 403
    assert anshul.get(f"/api/projects/{pid}").json()["name"] == "Brand Pulse"
