"""Every POC is published to Bitbucket: its own repo with main for the first live build, then a branch + pull request
per change, merged on request. Runs against a fake Bitbucket API and a local bare repo standing in for the remote."""

import json
import subprocess

import httpx
import pytest

from pocmaker import config, gitpush
from pocmaker.domain import Brief, Message, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import live
from pocmaker.store import EventBus, ProjectStore
from tests.test_core import FakeLLM

TOKEN = "bb-api-token-must-not-be-stored"
REAL_CLIENT = httpx.AsyncClient  # captured before any test patches it


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("BITBUCKET_EMAIL", "anshul@dpa.test")
    monkeypatch.setenv("BITBUCKET_API_TOKEN", TOKEN)
    s = config.get_settings().model_copy(update={"bitbucket_push": True, "bitbucket_workspace": "dpa",
                                                 "bitbucket_project": "POCM", "data_dir": tmp_path / "data"})
    monkeypatch.setattr(gitpush, "_settings", lambda: s)
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content or b"{}")
        calls.append((req.method, req.url.path, body, req.headers.get("authorization", "")))
        if req.url.path.endswith("/merge"):
            return httpx.Response(200, json={"state": "MERGED"})
        if req.url.path.endswith("/pullrequests"):
            return httpx.Response(201, json={"id": 7, "links": {"html": {"href": "https://bitbucket.org/dpa/x/pull-requests/7"}}})
        return httpx.Response(200, json={"links": {"html": {"href": f"https://bitbucket.org{req.url.path.replace('/2.0/repositories', '')}"}}})

    monkeypatch.setattr(gitpush.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler)))
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    monkeypatch.setattr(gitpush.Publisher, "remote_url", lambda self, slug: str(remote))

    store = ProjectStore(tmp_path / "data")
    orch = Orchestrator(store, EventBus(), FakeLLM())
    p = store.create("Invoice Tracker")
    p.brief, p.stage = Brief(title="Invoice Tracker", one_liner="Invoices in, flags out"), Stage.LIVE
    p.plan = {"tasks": []}
    ws = store.workspace(p.id)
    for rel, text in {"app/main.py": "app = 1\n", "docs/USER_GUIDE.md": "# Guide\n", "requirements.txt": "fastapi\n",
                      "frontend/node_modules/x.js": "junk", "data/app.db": "rows", "data/uploads/client.pdf": "secret",
                      "app/__pycache__/m.pyc": "bin", "data/vendors.csv": "a,b\n"}.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text, encoding="utf-8")
    return orch, p, ws, remote, calls


def files_on(remote, ref):
    return set(subprocess.run(["git", f"--git-dir={remote}", "ls-tree", "-r", "--name-only", ref],
                              capture_output=True, text=True, check=True).stdout.split())


async def test_first_live_build_gets_its_own_repo_and_main(setup):
    orch, p, ws, remote, calls = setup
    await gitpush.publish(orch, p)
    assert p.repo["slug"] == f"poc-invoice-tracker-{p.id[-6:]}" and p.repo["workspace"] == "dpa"
    method, path, body, auth = calls[0]
    assert (method, path) == ("POST", f"/2.0/repositories/dpa/{p.repo['slug']}")
    assert body["is_private"] is True and body["project"] == {"key": "POCM"} and body["description"] == "Invoices in, flags out"
    assert auth.startswith("Basic ")
    assert files_on(remote, "main") == {"app/main.py", "docs/USER_GUIDE.md", "requirements.txt", "data/vendors.csv"}
    assert "Published to Bitbucket" in p.messages[-1].content
    git_config = (orch.store.dir(p.id) / "repo.git" / "config").read_text()
    assert TOKEN not in git_config and "bitbucket.org" not in git_config  # no stored remote, no stored credentials
    assert not (ws / ".git").exists()  # the history lives outside the agents' workspace


async def test_each_change_goes_to_a_branch_with_a_pull_request_then_merges_on_request(setup):
    orch, p, ws, remote, calls = setup
    await gitpush.publish(orch, p)
    (ws / "app/main.py").write_text("app = 2  # vendor filter\n", encoding="utf-8")
    await gitpush.publish(orch, p, title="Add a vendor filter", summary="Lokesh asked for a vendor filter")
    branch = "change/1-add-a-vendor-filter"
    assert files_on(remote, branch) >= {"app/main.py"}
    log = subprocess.run(["git", f"--git-dir={remote}", "log", "--format=%s", branch], capture_output=True, text=True).stdout
    assert log.splitlines() == ["PoC Studio: Add a vendor filter", "PoC Studio: first live build of Invoice Tracker"]
    pr = next(c for c in calls if c[1].endswith("/pullrequests"))
    assert pr[2]["source"] == {"branch": {"name": branch}} and pr[2]["destination"] == {"branch": {"name": "main"}}
    q = next(q for q in p.questions if q.topic == "git-merge")
    assert q.options[0] == "Merge into main" and "pull request #7" in p.messages[-1].content
    q.answer = "Merge into main"
    await gitpush.on_answer(orch, p, q)
    merge = next(c for c in calls if c[1].endswith("/pullrequests/7/merge"))
    assert merge[2]["merge_strategy"] == "merge_commit" and p.repo["prs"][0]["merged"] is True
    assert "Merged" in p.messages[-1].content


async def test_saying_merge_in_chat_merges_the_open_pull_request(setup, monkeypatch):
    orch, p, ws, remote, calls = setup
    await gitpush.publish(orch, p)
    (ws / "app/main.py").write_text("app = 3\n", encoding="utf-8")
    await gitpush.publish(orch, p, title="Bar chart")
    p.messages.append(Message(role="user", content="looks good, merge it"))
    await live.change(orch, p)
    assert any(c[1].endswith("/pullrequests/7/merge") for c in calls)
    assert all(q.answer for q in p.questions if q.topic == "git-merge")


async def test_nothing_is_published_when_it_is_off(setup, monkeypatch):
    orch, p, ws, remote, calls = setup
    s = gitpush._settings().model_copy(update={"bitbucket_push": False})
    monkeypatch.setattr(gitpush, "_settings", lambda: s)
    await gitpush.publish(orch, p)
    assert p.repo is None and calls == []


async def test_a_bitbucket_failure_is_reported_not_fatal(setup, monkeypatch):
    orch, p, ws, remote, calls = setup

    def refuse(req):
        return httpx.Response(403, json={"error": {"message": "no admin:repository scope"}})

    monkeypatch.setattr(gitpush.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(refuse)))
    await gitpush.publish(orch, p)  # does not raise
    assert p.repo is None and p.messages[-1].meta.get("error") and "HTTP 403" in p.messages[-1].content
    assert TOKEN not in p.messages[-1].content


async def test_by_default_it_just_creates_the_repo(setup, monkeypatch):
    orch, p, ws, remote, calls = setup
    s = gitpush._settings().model_copy(update={"bitbucket_project": None})
    monkeypatch.setattr(gitpush, "_settings", lambda: s)
    await gitpush.publish(orch, p)
    assert [c[1] for c in calls] == [f"/2.0/repositories/dpa/{p.repo['slug']}"]  # no project calls
    assert "project" not in calls[0][2] and files_on(remote, "main") and "in project" not in p.messages[-1].content


async def test_optionally_each_poc_gets_its_own_project(setup, monkeypatch):
    orch, p, ws, remote, calls = setup
    s = gitpush._settings().model_copy(update={"bitbucket_project": None, "bitbucket_project_per_poc": True})
    monkeypatch.setattr(gitpush, "_settings", lambda: s)
    await gitpush.publish(orch, p)
    method, path, body, _ = calls[0]
    assert (method, path) == ("POST", "/2.0/workspaces/dpa/projects") and body["is_private"] is True
    key = body["key"]
    assert key[0] == "P" and key.isalnum() and key.isupper() and body["name"] == "Invoice Tracker (POC)"
    repo_call = calls[1]
    assert repo_call[1] == f"/2.0/repositories/dpa/{p.repo['slug']}" and repo_call[2]["project"] == {"key": key}
    assert p.repo["project"] == key and f"in project `{key}`" in p.messages[-1].content


async def test_if_bitbucket_refuses_a_new_project_the_repo_is_still_created(setup, monkeypatch):
    orch, p, ws, remote, calls = setup
    s = gitpush._settings().model_copy(update={"bitbucket_project": None, "bitbucket_project_per_poc": True})
    monkeypatch.setattr(gitpush, "_settings", lambda: s)
    seen = []

    def handler(req):
        seen.append(req.url.path)
        if req.url.path.endswith("/projects"):
            return httpx.Response(403, json={"error": {"message": "admin:project scope missing"}})
        return httpx.Response(200, json={"links": {"html": {"href": "https://bitbucket.org/dpa/x"}}})

    monkeypatch.setattr(gitpush.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler)))
    await gitpush.publish(orch, p)
    assert p.repo and p.repo["project"] is None and files_on(remote, "main")
    assert "admin:project:bitbucket" in p.messages[-1].content and not p.messages[-1].meta.get("error")
