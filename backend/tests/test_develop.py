"""Develop-stage scheduling: an agent parked on a user question must not block the rest of the build."""

import asyncio

from pocmaker.domain import AgentRun, Brief, Project, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop
from pocmaker.store import EventBus, ProjectStore


class NoLLM:
    def __getattr__(self, name):
        raise AssertionError(f"LLM should not be called ({name})")


async def test_waiting_task_does_not_block_others(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), NoLLM())
    p = store.create("t")
    p.brief = Brief(title="t")
    p.stage = Stage.DEVELOP
    p.plan = {"summary": "", "tasks": [
        {"id": "a", "title": "api", "files": ["a.py"], "depends_on": [], "status": "todo"},
        {"id": "b", "title": "needs user", "files": ["b.py"], "depends_on": [], "status": "todo"},
        {"id": "c", "title": "after a", "files": ["c.py"], "depends_on": ["a"], "status": "todo"},
    ]}
    answered = asyncio.Event()
    order: list[str] = []

    def fake_launch(orch_, p_, stage, round_no, specs, sem=None):
        pairs = []
        for s in specs:
            run = AgentRun(stage=stage, round=round_no, name=s.name, role=s.role, task="")
            p_.runs.append(run)
            tid = s.name.split(":")[1]

            async def go(run=run, tid=tid):
                run.status = "running"
                if tid == "b":
                    run.status = "waiting"
                    await answered.wait()
                    run.status = "running"
                await asyncio.sleep(0.01)
                order.append(f"{tid}@r{round_no}")
                run.status = "done"
                return {"summary": tid, "interfaces": f"{tid}-api"}

            pairs.append((run, asyncio.create_task(go())))
        return pairs

    async def fake_round(orch_, p_, stage, round_no, specs):
        return [{"status": "working", "summary": "ok"}]

    monkeypatch.setattr(develop, "launch", fake_launch)
    monkeypatch.setattr(develop, "run_round", fake_round)

    async def fake_verify(ws, project_dir=None):
        return [{"name": "smoke test", "cmd": "", "ok": True, "output": ""}]

    monkeypatch.setattr(develop, "verify", fake_verify)

    # Agents "write" their owned files so the on-disk check passes.
    for f in ("a.py", "b.py", "c.py"):
        (store.workspace(p.id) / f).write_text("x = 1\n")

    async def answer_later():
        while "c@r2" not in order:  # only answer after the dependent task has already run
            await asyncio.sleep(0.01)
        answered.set()

    await asyncio.wait_for(asyncio.gather(develop.run(orch, p), answer_later()), timeout=10)
    assert all(not t.get("feedback") for t in p.plan["tasks"])
    assert order.index("a@r1") < order.index("c@r2") < order.index("b@r1")
    assert all(t["status"] == "done" for t in p.plan["tasks"])
    assert p.plan["integration"]["status"] == "working"


async def test_task_that_writes_nothing_is_retried_with_feedback(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), NoLLM())
    p = store.create("t")
    p.brief, p.stage = Brief(title="t"), Stage.DEVELOP
    p.plan = {"summary": "", "tasks": [{"id": "a", "title": "api", "files": ["app/main.py"], "depends_on": [], "status": "todo"}]}
    ws_root = store.workspace(p.id)
    prompts: list[str] = []

    def fake_launch(orch_, p_, stage, round_no, specs, sem=None):
        pairs = []
        for s in specs:
            run = AgentRun(stage=stage, round=round_no, name=s.name, role=s.role, task="")
            prompts.append(s.task)

            async def go(run=run, attempt=len(prompts)):
                if attempt == 2:  # second attempt actually writes the file
                    (ws_root / "app").mkdir(exist_ok=True)
                    (ws_root / "app" / "main.py").write_text("app = None\n")
                run.status = "done"
                return {"summary": "claimed done"}

            pairs.append((run, asyncio.create_task(go())))
        return pairs

    async def fake_verify(ws, project_dir=None):
        return []

    monkeypatch.setattr(develop, "launch", fake_launch)
    monkeypatch.setattr(develop, "verify", fake_verify)
    await asyncio.wait_for(develop.run(orch, p), timeout=10)
    assert len(prompts) == 2 and "were not written: app/main.py" in prompts[1]
    assert p.plan["tasks"][0]["status"] == "done"
