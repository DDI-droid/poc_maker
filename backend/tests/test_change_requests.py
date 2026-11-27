"""Every change request, from anyone on the POC (or their agent), is planned into tasks with disjoint files and built by
parallel coding agents; new routes/fields join the binding contracts so those agents agree on the names."""

import asyncio

from pocmaker.domain import AgentRun, Brief, Message, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop, live
from pocmaker.store import EventBus, ProjectStore


class PlanLLM:
    """The orchestrator's planning of a change request: two independent tasks + a new route in the contracts."""

    async def complete_json(self, *a, **kw):
        return {"reply": "On it.", "tasks": [
            {"id": "x1", "title": "API: vendor filter param", "source": "user", "files": ["app/api.py"]},
            {"id": "x2", "title": "List: vendor filter dropdown", "source": "user", "files": ["frontend/src/List.tsx"]}],
            "contracts": {"api": [{"method": "GET", "path": "/api/invoices", "query": {"vendor": "str"}},
                                  {"method": "GET", "path": "/api/vendors"}],
                          "entities": [{"name": "Invoice", "fields": {"vendor_gstin": "str"}}]}}


async def test_every_change_request_is_planned_then_built_by_parallel_agents(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), PlanLLM())
    p = store.create("t")
    p.brief, p.stage = Brief(title="t"), Stage.LIVE
    p.deployment = {"status": "running"}
    p.plan = {"summary": "", "tasks": [{"id": "t1", "title": "base", "files": ["app/main.py"], "status": "done"}],
              "contracts": {"api": [{"method": "GET", "path": "/api/invoices"}],
                            "entities": [{"name": "Invoice", "fields": {"vendor_name": "str"}}]}}
    p.messages.append(Message(role="user", content="Add a vendor filter",
                              meta={"author": {"name": "Lokesh", "kind": "user"}}))
    rounds: list[list[str]] = []
    ws_root = store.workspace(p.id)

    def fake_launch(orch_, p_, stage, round_no, specs, sem=None):
        rounds.append([s.name.split(":")[1] for s in specs])
        pairs = []
        for s in specs:
            run = AgentRun(stage=stage, round=round_no, name=s.name, role=s.role, task="")
            tid = s.name.split(":")[1]
            f = next(t for t in p_.plan["tasks"] if t["id"] == tid)["files"][0]

            async def go(run=run, f=f):
                (ws_root / f).parent.mkdir(parents=True, exist_ok=True)
                (ws_root / f).write_text("x = 1\n")
                run.status = "done"
                return {"summary": "ok"}

            pairs.append((run, asyncio.create_task(go())))
        return pairs

    async def ok_verify(ws, project_dir=None):
        return [{"name": "backend import", "cmd": "", "ok": True, "output": ""}]

    async def no_tests(orch_, p_, ws, round_no, **kw):
        return round_no

    monkeypatch.setattr(develop, "launch", fake_launch)
    monkeypatch.setattr(develop, "verify", ok_verify)
    monkeypatch.setattr(develop.acceptance, "write_tests", no_tests)
    (ws_root / "app").mkdir(parents=True, exist_ok=True)
    (ws_root / "app/main.py").write_text("app = 1\n")
    deployed = []

    async def fake_deploy(o, proj):
        deployed.append(proj.id)

    monkeypatch.setattr(live.deploy, "run", fake_deploy)
    await asyncio.wait_for(live.change(orch, p), timeout=10)  # the path every live message takes
    assert deployed == [p.id] and p.stage == Stage.LIVE
    assert rounds == [["x1", "x2"]]  # both tasks of the change in one parallel round
    plan_msg = next(m for m in p.messages if m.meta.get("kind") == "change-plan")
    assert "2 tasks, 2 starting in parallel" in plan_msg.content and "contract update" in plan_msg.content
    apis = {(a["method"], a["path"]) for a in p.plan["contracts"]["api"]}
    assert ("GET", "/api/vendors") in apis and len(p.plan["contracts"]["api"]) == 2  # existing route not duplicated
    assert p.plan["contracts"]["entities"][0]["fields"] == {"vendor_name": "str", "vendor_gstin": "str"}
    assert "/api/vendors" in (ws_root / "CONTRACTS.md").read_text(encoding="utf-8")  # agents get the new route
