"""When the build checks fail, PoC Studio repairs the build itself before deploying (box1 live run: 4 of 7 tasks ran
out of steps, the backend had no app/main.py, and the broken build was deployed anyway)."""

import asyncio

from pocmaker import stages
from pocmaker.domain import AgentRun, Brief, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop, live
from pocmaker.store import EventBus, ProjectStore
from tests.test_develop import NoLLM


def _project(tmp_path):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), NoLLM())
    p = store.create("t")
    p.brief, p.stage = Brief(title="t"), Stage.DEVELOP
    p.plan = {"summary": "", "tasks": [
        {"id": "ui", "title": "frontend", "files": ["frontend/App.tsx"], "depends_on": [], "status": "todo"},
        {"id": "api", "title": "backend core", "files": ["app/main.py"], "depends_on": [], "status": "todo"}]}
    return orch, p, store.workspace(p.id)


def _fakes(monkeypatch, ws_root, *, recovery_writes: bool):
    """Build rounds: 'ui' writes its file, 'api' always runs out of steps. Recovery coding agents (run via run_round)
    write their files when recovery_writes. Build checks pass once app/main.py exists."""
    calls = {"recovery_prompts": [], "integrator": 0, "verify": 0}

    def fake_launch(orch_, p_, stage, round_no, specs, sem=None):
        pairs = []
        for s in specs:
            run = AgentRun(stage=stage, round=round_no, name=s.name, role=s.role, task="")
            tid = s.name.split(":")[1]

            async def go(run=run, tid=tid):
                if tid == "ui":
                    (ws_root / "frontend").mkdir(exist_ok=True)
                    (ws_root / "frontend/App.tsx").write_text("export default 1\n" * 3)
                run.status = "done"
                return {"summary": "ran out of steps", "incomplete": tid == "api"}

            pairs.append((run, asyncio.create_task(go())))
        return pairs

    async def fake_round(orch_, p_, stage, round_no, specs):
        out = []
        for s in specs:
            if s.name.startswith("dev:"):
                calls["recovery_prompts"].append(s.task)
                if recovery_writes:
                    (ws_root / "app").mkdir(exist_ok=True)
                    (ws_root / "app/main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
            else:
                calls["integrator"] += 1
            out.append({"summary": "done"})
        return out

    async def fake_verify(ws, project_dir=None):
        calls["verify"] += 1
        ok = (ws.root / "app/main.py").exists()
        return [{"name": "backend import", "cmd": "python -c 'import app.main'", "ok": ok,
                 "output": "" if ok else "ModuleNotFoundError: No module named 'app.main'"}]

    async def no_tests(orch_, p_, ws, round_no, **kw):
        return round_no

    monkeypatch.setattr(develop, "launch", fake_launch)
    monkeypatch.setattr(develop, "run_round", fake_round)
    monkeypatch.setattr(develop, "verify", fake_verify)
    monkeypatch.setattr(develop.acceptance, "write_tests", no_tests)
    return calls


async def test_a_task_that_failed_gets_a_recovery_agent_and_the_build_works(tmp_path, monkeypatch):
    orch, p, ws_root = _project(tmp_path)
    calls = _fakes(monkeypatch, ws_root, recovery_writes=True)
    await asyncio.wait_for(develop.run(orch, p), timeout=10)
    api = next(t for t in p.plan["tasks"] if t["id"] == "api")
    assert api["status"] == "done"  # failed twice in the build rounds, then recovered
    assert "Recovery attempt" in calls["recovery_prompts"][0] and "app/main.py" in calls["recovery_prompts"][0]
    assert p.plan["integration"]["build_ok"] is True and develop.deployable(p)


async def test_a_build_that_stays_broken_is_repaired_then_not_deployed(tmp_path, monkeypatch):
    orch, p, ws_root = _project(tmp_path)
    calls = _fakes(monkeypatch, ws_root, recovery_writes=False)
    deployed = []

    async def noop(o, proj):
        pass

    async def fake_deploy(o, proj):
        deployed.append(proj.id)

    monkeypatch.setattr(stages, "RUNNERS", {Stage.SURVEY: noop, Stage.PLAN: noop, Stage.DEVELOP: develop.run,
                                            Stage.DEPLOY: fake_deploy})
    await asyncio.wait_for(orch.advance(p), timeout=10)
    assert deployed == [] and p.stage == Stage.DEVELOP and not develop.deployable(p)
    repairs = [m.content for m in p.messages if "Repairing it myself" in m.content]
    assert len(repairs) == 1 and "backend import" in repairs[0]  # one chat line; each pass shows in the status
    assert len(calls["recovery_prompts"]) == 1 + orch.settings.repair_cycles  # after the rounds + each repair pass
    assert "still fails" in p.messages[-1].content and "not deployed" in p.messages[-1].content
    assert "not deployed" in p.status_line


async def test_a_live_change_that_breaks_the_build_keeps_the_running_version(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), NoLLM())
    p = store.create("t")
    p.stage, p.plan = Stage.LIVE, {"tasks": []}
    p.deployment = {"status": "running", "url": "http://127.0.0.1:9100"}
    orch.user_message  # the change request itself is read by _absorb (faked)
    deployed = []

    async def absorb(o, proj, msgs, needs, extra):
        return 1

    async def broken_build(o, proj):
        proj.plan["integration"] = {"build_ok": False}

    async def fake_deploy(o, proj):
        deployed.append(proj.id)

    monkeypatch.setattr(develop, "unhandled_user_messages", lambda proj: ["make it blue"])
    monkeypatch.setattr(develop, "_absorb", absorb)
    monkeypatch.setattr(develop, "run", broken_build)
    monkeypatch.setattr(live.deploy, "run", fake_deploy)
    await live.change(orch, p)
    assert deployed == [] and p.stage == Stage.LIVE and p.deployment["status"] == "running"
    assert "previous version is still running" in p.messages[-1].content


def test_missing_requirements_are_generated_from_the_backends_imports(tmp_path):
    """box1 live test: no requirements.txt, so `fastapi` was never installed and the backend import failed through
    two repair passes."""
    root = tmp_path / "ws"
    (root / "app" / "routers").mkdir(parents=True)
    (root / "app" / "main.py").write_text(
        "import os, json\nfrom fastapi import FastAPI, UploadFile, File\nfrom app.routers import invoices\n"
        "from .db import init\nimport httpx\nimport yaml\napp = FastAPI()\n", encoding="utf-8")
    (root / "app" / "db.py").write_text("import sqlite3\nfrom dateutil import parser\n", encoding="utf-8")
    (root / "app" / "routers" / "invoices.py").write_text("from pydantic import BaseModel\n", encoding="utf-8")
    written = develop.ensure_requirements(root)
    pkgs = (root / "requirements.txt").read_text(encoding="utf-8").split()
    assert pkgs[:2] == ["fastapi", "uvicorn[standard]"]
    assert {"httpx", "pyyaml", "python-dateutil", "pydantic", "python-multipart"} <= set(pkgs)
    assert not {"os", "json", "sqlite3", "app", "routers", "db", "invoices"} & set(pkgs)  # stdlib and local modules
    assert "httpx" in written
    assert develop.ensure_requirements(root) is None  # never overwrites an existing file


def test_the_plan_always_gives_requirements_txt_to_a_task():
    from pocmaker.stages import plan as plan_mod

    p = plan_mod.normalise({"tasks": [
        {"id": "t1", "title": "ui", "files": ["frontend/src/App.tsx"]},
        {"id": "t2", "title": "api", "files": ["app/main.py", "app/api.py"]}]})
    assert "requirements.txt" in next(t for t in p["tasks"] if t["id"] == "t2")["files"]
    owned = plan_mod.normalise({"tasks": [{"id": "t1", "title": "api", "files": ["app/main.py", "requirements.txt"]}]})
    assert owned["tasks"][0]["files"].count("requirements.txt") == 1


def test_the_docker_image_never_ships_runtime_state(tmp_path):
    """box1 live test: 471 test invoices in data/invoices.db (6 expected) and a pydeps/ folder went into the image."""
    from pocmaker.stages import deploy

    (tmp_path / ".dockerignore").write_text("node_modules\ncustom-thing\n", encoding="utf-8")
    deploy.ensure_dockerignore(tmp_path)
    lines = (tmp_path / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["node_modules", "custom-thing"]  # the agents' own entries are kept
    assert {"**/*.db", "**/*.sqlite", "**/*.sqlite3", "pydeps", "tests", ".venv"} <= set(lines)  # sub-folders too
    assert lines.count("node_modules") == 1
    deploy.ensure_dockerignore(tmp_path)
    assert (tmp_path / ".dockerignore").read_text(encoding="utf-8").splitlines() == lines  # idempotent
