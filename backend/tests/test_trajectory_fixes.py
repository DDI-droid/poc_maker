"""Fixes from the CuisineScope trajectories on box1 (24 Nov 2026), each replayed as a scenario:
- "I'll fold this in at the next checkpoint" was posted for requests the build could no longer take, and for agents'
  "just testing the connection, no change requested";
- "not right now" could not stop a change;
- an app whose only data source needed a missing key went live empty, with a vague "features stay off";
- a real bug (saving then reloading an analysis) went live because repairs only target build checks;
- repair agents ran out of steps after long reading; the plan left the frontend setup files unowned."""

import asyncio
import time

from pocmaker import orchestrator as orch_mod
from pocmaker.domain import Brief, Message, SecretRequirement, Stage
from pocmaker.orchestrator import Orchestrator, not_a_request
from pocmaker.stages import deploy, develop
from pocmaker.stages.plan import FRONTEND_SETUP, normalise
from pocmaker.store import EventBus, ProjectStore
from tests.test_develop import NoLLM
from tests.test_repair_loop import BEFORE_REPAIR, _setup


def _orch(tmp_path, stage=Stage.DEVELOP):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), NoLLM())
    p = store.create("t")
    p.brief, p.stage = Brief(title="t"), stage
    p.plan = {"summary": "", "tasks": []}
    routed = []
    orch.run = lambda pid, step: routed.append(pid)
    return orch, p, routed


async def _busy(orch, p):
    """A step is running for this project (so a new message gets an acknowledgement)."""
    orch._tasks[p.id] = asyncio.ensure_future(asyncio.sleep(30))


# ---------- honest acknowledgements ----------

async def test_an_agents_connection_test_is_not_work(tmp_path):
    orch, p, routed = _orch(tmp_path)
    await _busy(orch, p)
    m = await orch.user_message(p.id, "Hi 👋 Shashank's agent (Claude) here, just testing the connection. "
                                      "No change requested.", [], author={"id": "u1", "name": "Shashank's agent", "kind": "agent"})
    assert m.meta["handled"] is True and routed == []
    assert p.messages[-1].content.startswith("Connected ✓") and "fold" not in p.messages[-1].content


async def test_thanks_after_the_build_started_asks_for_nothing_but_ok_in_clarify_is_an_answer(tmp_path):
    orch, p, routed = _orch(tmp_path, Stage.LIVE)
    m = await orch.user_message(p.id, "thanks!", [])
    assert m.meta["handled"] is True and routed == [] and p.messages[-1] is m  # no reply at all
    assert not not_a_request("ok", Stage.CLARIFY) and not not_a_request("Add a CSV export", Stage.LIVE)


async def test_a_request_during_the_build_rounds_joins_the_next_round(tmp_path):
    orch, p, routed = _orch(tmp_path)
    await _busy(orch, p)
    orch.absorbing.add(p.id)
    await orch.user_message(p.id, "can we use a free location thing and not google places api", [])
    assert p.messages[-1].content == "Got it. I'll add this to the build at its next round." and routed == [p.id]


async def test_a_request_after_the_build_rounds_is_promised_as_a_change_not_a_checkpoint(tmp_path):
    orch, p, routed = _orch(tmp_path)
    await _busy(orch, p)  # rounds are over (integration, repair, design review): not absorbing
    await orch.user_message(p.id, "can we use a free location thing and not google places api", [])
    assert "past the point" in p.messages[-1].content and "right after it's done" in p.messages[-1].content
    p.stage = Stage.SURVEY
    await orch.user_message(p.id, "also add Pune", [])
    assert p.messages[-1].content == "Got it. I'll take this into account in the plan and the build."


async def test_messages_sent_while_planning_reach_the_build(tmp_path, monkeypatch):
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (True, ""))
    p.messages.append(Message(role="user", content="build CuisineScope", ts=time.time() - 60))
    p.plan["made_at"] = time.time() - 30
    p.messages.append(Message(role="user", content="also add Pune", ts=time.time()))
    seen = []

    async def absorb(orch_, p_, msgs, needs, extra):
        seen.extend(msgs)
        return 0

    monkeypatch.setattr(develop, "_absorb", absorb)
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    assert seen == ["also add Pune"]  # the older message was in the plan; the newer one is read by the build
    assert p.id not in orch.absorbing  # rounds over: later requests become a change


# ---------- "not now" cancels ----------

async def test_not_now_cancels_a_change_that_has_not_started(tmp_path):
    orch, p, _ = _orch(tmp_path)
    p.plan["tasks"] = [
        {"id": "t14", "title": "Replace Google Places with OpenStreetMap", "files": ["app/places.py"], "status": "todo"},
        {"id": "t15", "title": "Refresh the visual design", "files": ["frontend/src/App.css"], "status": "running"},
        {"id": "t16", "title": "Depends on t14", "files": ["app/x.py"], "status": "todo", "depends_on": ["t14"]}]
    develop.cancel_tasks(orch, p, ["t14", "t15", "nope"])
    statuses = {t["id"]: t["status"] for t in p.plan["tasks"]}
    assert statuses == {"t14": "cancelled", "t15": "running", "t16": "todo"}
    msg = p.messages[-1].content
    assert "Cancelled: Replace Google Places with OpenStreetMap" in msg and "Already being built" in msg
    assert "cancelled" in develop.FINISHED  # t16's dependency counts as settled: it can still run


async def test_the_change_planner_can_cancel(tmp_path):
    orch, p, _ = _orch(tmp_path)
    p.plan["tasks"] = [{"id": "x1", "title": "Use OpenStreetMap", "files": ["app/places.py"], "status": "todo"}]

    class LLM:
        async def complete_json(self, *a, **k):
            return {"reply": "Okay, holding off on OpenStreetMap.", "cancel": ["x1"], "tasks": []}

    orch.llm = LLM()
    added = await develop._absorb(orch, p, ["not right now"], [], 0)
    assert added == 0 and p.plan["tasks"][0]["status"] == "cancelled"
    assert "ids of its" in develop.ABSORB and '"cancel"' in develop.ABSORB


# ---------- no empty apps, honest live message ----------

def test_the_live_message_says_what_missing_keys_turn_off_and_what_still_fails(tmp_path):
    store = ProjectStore(tmp_path)
    p = store.create("t")
    p.secrets = [SecretRequirement(name="GOOGLE_PLACES_API_KEY", service="Google Places API", status="later",
                                   purpose="Server-side discovery of real nearby places and reviews")]
    p.plan = {"integration": {"remaining": ["acceptance (api): 1 failed", "acceptance (ui flows): FAIL Save a shared named analysis"]}}
    notes = deploy.live_notes(p)
    assert "Until then these don't work" in notes and "Server-side discovery of real nearby places" in notes
    assert "**Known issues**: acceptance (api), acceptance (ui flows) still fail" in notes
    p.secrets, p.plan = [], {}
    assert deploy.live_notes(p) == ""


def test_clarify_and_plan_keep_the_first_screens_useful_without_keys():
    from pocmaker.stages import clarify, plan

    assert "clearly labelled sample data until those sources are" in clarify.SYSTEM
    assert "Nothing may be empty on first open, even before anyone adds a key" in plan.PLANNER
    assert "OpenStreetMap" in plan.PLANNER


# ---------- acceptance passes after the build works ----------

def _acceptance_checks(build_ok: bool, acc_ok: bool, why: str = ""):
    return [{"name": "backend import", "cmd": "import", "ok": build_ok, "output": "" if build_ok else why},
            {"name": "acceptance (ui flows)", "cmd": "flows", "ok": acc_ok,
             "output": "" if acc_ok else "FAIL Save a shared named analysis: reading 'length'"}]


async def test_failing_acceptance_tests_get_their_own_passes(tmp_path, monkeypatch):
    # Build checks pass from the start; the acceptance test passes once two acceptance passes have run.
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (True, ""))

    async def verify(w, project_dir=None):
        n = sum(1 for s in calls["integrator"] if "acceptance" in s.name)
        return _acceptance_checks(True, n >= 2)

    monkeypatch.setattr(develop, "verify", verify)
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    acc = [s for s in calls["integrator"] if "acceptance" in s.name]
    assert len(acc) == 2 and all(develop.ACCEPTANCE_NOTE in s.task for s in acc)
    assert p.plan["integration"]["status"] == "working"


async def test_an_acceptance_fix_that_breaks_the_build_is_undone(tmp_path, monkeypatch):
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (True, ""))

    async def verify(w, project_dir=None):
        broken = "BROKEN" in (w.root / "app/main.py").read_text(encoding="utf-8")
        return _acceptance_checks(not broken, False, "SyntaxError")

    async def fake_round(orch_, p_, stage, round_no, specs):
        for s in specs:
            calls["integrator"].append(s)
            if "acceptance" in s.name:  # the acceptance fixer breaks the backend
                (root / "app/main.py").write_text("BROKEN\n", encoding="utf-8")
        return [{"summary": "done"} for _ in specs]

    monkeypatch.setattr(develop, "verify", verify)
    monkeypatch.setattr(develop, "run_round", fake_round)
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    assert (root / "app/main.py").read_text(encoding="utf-8") == "app = 1\n"
    assert p.plan["integration"]["build_ok"] is True and develop.deployable(p)
    assert len([s for s in calls["integrator"] if "acceptance" in s.name]) == 1  # stopped after the undo


# ---------- repair agents: budget and warnings; setup files owned ----------

async def test_repair_agents_get_30_steps_and_a_warning_before_they_run_out(tmp_path, monkeypatch):
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (len(c["integrator"]) >= BEFORE_REPAIR, "err"))
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    spec = calls["integrator"][0]
    assert spec.max_steps == develop.FIXER_STEPS == 30
    assert spec.checkpoint(22, 30).startswith("Step 22 of 30: 8 steps left") and spec.checkpoint(27, 30)
    assert spec.checkpoint(10, 30) is None


def test_the_frontend_setup_files_belong_to_the_app_shell():
    plan = normalise({"tasks": [
        {"id": "shell", "title": "App shell", "files": ["frontend/src/App.tsx", "frontend/src/App.css"]},
        {"id": "views", "title": "Views", "files": ["frontend/src/components/Map.tsx", "frontend/package.json"]},
        {"id": "api", "title": "API", "files": ["app/main.py"]}]})
    shell = next(t for t in plan["tasks"] if t["id"] == "shell")
    views = next(t for t in plan["tasks"] if t["id"] == "views")
    assert "frontend/package.json" in views["files"] and "frontend/package.json" not in shell["files"]  # kept
    assert all(f in shell["files"] for f in FRONTEND_SETUP if f != "frontend/package.json")
    assert sum(f == "frontend/vite.config.ts" for t in plan["tasks"] for f in t["files"]) == 1


def test_no_frontend_no_setup_files():
    plan = normalise({"tasks": [{"id": "api", "title": "API", "files": ["app/main.py"]}]})
    assert not any(f.startswith("frontend/") for t in plan["tasks"] for f in t["files"])
    assert orch_mod.TESTING.search("Testing my connection, please ignore")


def test_a_change_is_named_after_what_it_builds_not_the_last_message(tmp_path):
    from pocmaker.stages.live import change_title

    store = ProjectStore(tmp_path)
    p = store.create("t")
    p.plan = {"tasks": [{"id": "t1", "title": "Old", "source": "plan"},
                        {"id": "t15", "title": "Refresh the app's visual design", "source": "user"},
                        {"id": "t16", "title": "OSM fallback attribution", "source": "agent"}]}
    msgs = ["fix your design", "Hi, Lokesh's agent here, just testing the connection."]
    assert change_title(p, 1, msgs) == "Refresh the app's visual design"
    p.plan["tasks"][1]["source"] = "agent"
    assert change_title(p, 1, msgs) == "Refresh the app's visual design; OSM fallback attribution"
    assert change_title(p, 3, msgs) == msgs[-1][:80]  # no new tasks (a retry): fall back to the message
