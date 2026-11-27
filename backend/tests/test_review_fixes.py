"""Regressions for the dev_lok review: key isolation, queued redeploys, nested-zip budget, late uploads, change
requests that must not be dropped, cost tracking that never breaks a call, digest budget, failed extractions."""

import asyncio
import io
import json
import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

from pocmaker import costs, ingest as ingest_mod, sandbox
from pocmaker.domain import Attachment, Brief, Message, Project, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import deploy, develop
from pocmaker.store import EventBus, ProjectStore
from pocmaker.workspace import Workspace
from tests.test_core import FakeLLM

FAKE_KEY = "sk-pocmaker-own-key-must-not-leak"


# ---------- key isolation ----------

def test_clean_env_drops_provider_and_credential_like_vars(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("SUTRADHAR_API_KEY", FAKE_KEY)
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_KEY)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.local:3128")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/certs/ca.pem")
    monkeypatch.setenv("SOME_RANDOM_VAR", "x")
    env = sandbox.clean_env({"CI": "1"})
    assert FAKE_KEY not in env.values()
    assert "SOME_RANDOM_VAR" not in env  # allowlist, not denylist
    assert env["HTTPS_PROXY"] == "http://proxy.local:3128" and env["SSL_CERT_FILE"] == "/etc/ssl/certs/ca.pem"
    assert env["CI"] == "1" and "PATH" in env


async def test_agent_shell_and_build_checks_cannot_read_pocmakers_key(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    ws = Workspace(tmp_path)
    ws.ro_binds = [Path(sys.executable).parent.parent]  # the test's interpreter lives outside the workspace
    py = Path(sys.executable).as_posix()
    out = await ws.run(f'"{py}" -c "import os; print(sorted(k for k in os.environ if \'KEY\' in k), '
                       f'os.environ.get(\'OPENAI_API_KEY\'))"')
    assert out.startswith("exit 0") and FAKE_KEY not in out and "None" in out


def test_docker_env_file_is_private_and_removed():
    with deploy._env_file({"LLM_API_KEY": "user-key", "PORT": "8000"}) as path:
        text = Path(path).read_text(encoding="utf-8")
        assert "LLM_API_KEY=user-key\n" in text and "PORT=8000\n" in text
        if os.name == "posix":
            assert os.stat(path).st_mode & 0o777 == 0o600
    assert not Path(path).exists()


# ---------- a redeploy requested while a step runs is not lost ----------

async def test_step_requested_while_busy_runs_after_the_current_one(tmp_path):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), FakeLLM())
    p = store.create("t")
    gate, order = asyncio.Event(), []

    async def long_step(proj):
        order.append("deploy-1")
        await gate.wait()

    async def restart(proj):
        order.append("restart")

    orch.run(p.id, long_step)
    await asyncio.sleep(0)
    orch.run(p.id, restart)  # key A saved mid-deploy
    orch.run(p.id, restart)  # key B saved: one restart covers both (it reads the latest keys)
    gate.set()
    await orch._tasks[p.id]
    assert order == ["deploy-1", "restart"]


# ---------- nested zips share one budget ----------

async def test_nested_zips_draw_from_one_upload_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest_mod, "MAX_ARCHIVE_FILES", 6)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        for i in range(3):
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as zi:
                for j in range(4):
                    zi.writestr(f"doc{j}.txt", f"inner {i} file {j}")
            z.writestr(f"part{i}.zip", inner.getvalue())
    atts = await ingest_mod.ingest_archive(FakeLLM(), tmp_path, "bundle.zip", outer.getvalue())
    docs = [a for a in atts if a.kind != "archive"]
    # 3 inner zips use 3 of the 6 slots; only 3 documents fit in total (per-zip limits would have allowed 12).
    assert len(docs) == 3


async def test_failed_extraction_is_not_saved_as_document_text(tmp_path):
    att = await ingest_mod.ingest(FakeLLM(), tmp_path, "broken.pdf", b"%PDF-1.4 not really a pdf")
    assert att.meta.get("error") and "text_path" not in att.meta
    assert not (tmp_path / "text").exists() or not any((tmp_path / "text").rglob("*.txt"))


# ---------- files shared after the first build reach the workspace ----------

def _staging_project(tmp_path: Path, names: list[str]) -> tuple[NS, Project, Workspace]:
    store = ProjectStore(tmp_path / "store")
    p = store.create("t")
    for n in names:
        src = store.dir(p.id) / "uploads" / n
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(f"content of {n}", encoding="utf-8")
        p.attachments.append(Attachment(filename=n, mime="text/plain", kind="text", size=src.stat().st_size,
                                        path=f"uploads/{n}", digest=f"digest {n}"))
    return NS(store=store), p, Workspace(tmp_path / "ws")


def test_late_uploads_are_staged_on_the_next_build(tmp_path):
    orch, p, ws = _staging_project(tmp_path, ["a.txt"])
    assert "Copied 1" in develop.stage_user_files(orch, p, ws)
    src = orch.store.dir(p.id) / "uploads" / "prices.txt"
    src.write_text("late upload", encoding="utf-8")
    p.attachments.append(Attachment(filename="prices.txt", mime="text/plain", kind="text", size=11,
                                    path="uploads/prices.txt", digest="prices"))
    assert "Copied 1" in develop.stage_user_files(orch, p, ws)
    assert (ws.root / "data/uploads/prices.txt").read_text(encoding="utf-8") == "late upload"
    assert "data/uploads/prices.txt" in (ws.root / "data/uploads/INDEX.md").read_text(encoding="utf-8")
    assert develop.stage_user_files(orch, p, ws) is None  # nothing new


def test_files_over_the_size_limit_are_not_advertised(tmp_path, monkeypatch):
    monkeypatch.setattr(develop, "MAX_STAGED_BYTES", 20)
    orch, p, ws = _staging_project(tmp_path, ["small.txt", "big.txt"])
    p.attachments[1].size = 10_000
    develop.stage_user_files(orch, p, ws)
    idx = develop.files_index(p)
    assert "small.txt" in idx and "big.txt" not in idx


# ---------- change requests are never silently dropped ----------

class AbsorbLLM:
    def __init__(self, reply):
        self.reply = reply

    async def complete_json(self, *a, **kw):
        return self.reply


async def _absorb(tmp_path, tasks, reply, user_msgs, needs=()):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), AbsorbLLM(reply))
    p = store.create("t")
    p.brief = Brief(title="t")
    p.plan = {"tasks": tasks}
    added = await develop._absorb(orch, p, list(user_msgs), list(needs), 0)
    return p, added


async def test_user_change_reusing_a_done_tasks_title_is_added(tmp_path):
    tasks = [{"id": "t1", "title": "Dashboard UI", "files": ["frontend/src/Dash.tsx"], "status": "done"}]
    reply = {"reply": "Will update the dashboard.", "tasks": [
        {"id": "x1", "title": "Dashboard UI", "source": "user", "files": ["frontend/src/Dash.tsx"]}]}
    p, added = await _absorb(tmp_path, tasks, reply, ["make the chart a bar chart"])
    assert added == 1 and p.plan["tasks"][-1]["status"] == "todo"


async def test_user_change_to_files_of_a_running_task_waits_for_it(tmp_path):
    tasks = [{"id": "t1", "title": "Dashboard", "files": ["frontend/src/Dash.tsx"], "status": "running"}]
    reply = {"tasks": [{"id": "x1", "title": "Dashboard: bar chart", "source": "user",
                        "files": ["frontend/src/Dash.tsx"], "depends_on": []}]}
    p, added = await _absorb(tmp_path, tasks, reply, ["bar chart please"])
    assert added == 1 and p.plan["tasks"][-1]["depends_on"] == ["t1"]


async def test_agent_need_already_covered_by_a_pending_task_is_skipped(tmp_path):
    tasks = [{"id": "t1", "title": "API", "files": ["app/api.py"], "status": "todo"}]
    reply = {"tasks": [{"id": "x1", "title": "Add route", "source": "agent", "files": ["app/api.py"]}]}
    p, added = await _absorb(tmp_path, tasks, reply, [], ["[t2] api.py needs a /stats route"])
    assert added == 0 and len(p.plan["tasks"]) == 1


async def test_running_task_keeps_ownership_of_files_a_follow_up_also_lists(tmp_path):
    ws = Workspace(tmp_path)
    tasks = [{"id": "t1", "files": ["a.py"], "status": "todo", "depends_on": []},
             {"id": "x1", "files": ["a.py"], "status": "todo", "depends_on": ["t1"]}]
    ws.owners = develop.round_owners(tasks, {t["id"]: t["status"] for t in tasks}, active={"t1"})
    assert ws.can_write("a.py", "t1") is None and ws.can_write("a.py", "x1")
    tasks[0]["status"] = "done"  # once the original is done, the follow-up owns the file
    ws.owners = develop.round_owners(tasks, {t["id"]: t["status"] for t in tasks}, active={"x1"})
    assert ws.can_write("a.py", "x1") is None


# ---------- cost tracking never breaks a served call ----------

def test_bad_pricing_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(costs, "model_prices", lambda model: {"long_context_threshold": 10, "input": 1.0})
    monkeypatch.setattr(costs, "record", lambda entry: None)
    entry = costs.record_call(call_id="c1", role="coder", provider="openai", model="m", request={}, started=0.0,
                              status="ok", response={"usage": {"prompt_tokens": 50, "completion_tokens": 5}})
    assert entry["billing"] == "billed" and entry["cost_usd"] is None and "pricing failed" in entry["cost_note"]


# ---------- prompt budget holds for many files ----------

def test_attachment_digests_stay_within_budget(tmp_path):
    orch = Orchestrator(ProjectStore(tmp_path), EventBus(), FakeLLM())
    p = Project(name="t")
    p.attachments = [Attachment(filename=f"doc{i}.txt", mime="text/plain", kind="text", size=5000, path=f"u/{i}",
                                digest="x" * 5000) for i in range(400)]
    text = orch.attachment_digests(p, budget=160_000)
    assert len(text) <= 160_000 + 4000 and "more files (names only" in text


async def test_retrying_by_message_clears_the_previous_error(tmp_path):
    """box1 live run: a clarify failure says 'send a message to retry', but only /resume (which needs a brief)
    cleared the error, so it stayed set after a successful retry."""
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), FakeLLM())
    p = store.create("t")

    async def boom(proj):
        raise RuntimeError("model unreachable")

    async def fine(proj):
        pass

    orch.run(p.id, boom)
    await orch._tasks[p.id]
    assert p.error and "unreachable" in p.error
    orch.run(p.id, fine)
    await orch._tasks[p.id]
    assert p.error is None


async def test_a_failed_deploy_is_not_marked_live(tmp_path, monkeypatch):
    """box1 live run: deploy failed after 3 attempts but the project still moved to Live."""
    from pocmaker import stages

    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), FakeLLM())
    p = store.create("t")
    outcome = {"status": "failed"}

    async def noop(o, proj):
        pass

    async def fake_deploy(o, proj):
        proj.deployment = dict(outcome)

    monkeypatch.setattr(stages, "RUNNERS", {Stage.SURVEY: noop, Stage.PLAN: noop, Stage.DEVELOP: noop,
                                            Stage.DEPLOY: fake_deploy})
    await orch.advance(p)
    assert p.stage == Stage.DEPLOY and "failed" in p.status_line.lower()
    outcome["status"] = "running"
    await orch.advance(p)  # a retry starts from Deploy and goes live once it works
    assert p.stage == Stage.LIVE


async def test_deleting_a_project_stops_its_pipeline_and_it_stays_deleted(tmp_path):
    """box1 final test: after DELETE, the project's survey kept calling the model and re-created its folder."""
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), FakeLLM())
    p = store.create("t")
    started, finished = asyncio.Event(), []

    async def long_step(proj):
        started.set()
        await asyncio.sleep(30)
        finished.append(True)

    orch.run(p.id, long_step)
    await started.wait()
    task = orch._tasks[p.id]
    orch.cancel(p.id)
    store.delete(p.id)
    await asyncio.sleep(0)
    assert task.cancelled() or task.done()
    store.save(p)  # a late save from anything still holding the object
    assert not (tmp_path / "projects" / p.id / "project.json").exists() and store.get(p.id) is None
    assert finished == []
