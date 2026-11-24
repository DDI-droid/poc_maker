"""The build repairs itself until it works (box1, CuisineScope, 24 Nov 2026): a repair agent inserted an if/else in
front of an existing elif, ran out of steps before compiling, and the two repair passes ran out. The build had worked
before the design fixes, yet nothing went back to that version.

Now: a Python edit that would stop a file compiling is refused; there are 12 repair passes, escalating when a failure
doesn't change; and design fixes that break a working build are rolled back."""

import asyncio

import pytest

from pocmaker.domain import AgentRun, Brief, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop
from pocmaker.store import EventBus, ProjectStore
from pocmaker.workspace import Workspace
from tests.test_develop import NoLLM

# ---------- the edit guard, replaying the CuisineScope edit ----------

ORIGINAL = '''def _opportunity(relevant, gap, cuisine, top_competitors):
    if not relevant:
        angle = f"Establish an accessible {cuisine.lower()} offer."
    elif gap >= 55:
        angle = f"Lead with consistent quality for {cuisine.lower()}."
    else:
        angle = f"Differentiate the {cuisine.lower()} offer."
    return angle, [r["name"] for r in top_competitors]
'''
# What the repair agent did: wrapped the first branch in its own if/else, leaving `elif gap >= 55:` dangling.
BAD_OLD = '''    if not relevant:
        angle = f"Establish an accessible {cuisine.lower()} offer."
'''
BAD_NEW = '''    if not relevant:
        competitors_to_beat = []
        angle = f"Establish an accessible {cuisine.lower()} offer."
    else:
        competitors_to_beat = [r["name"] for r in top_competitors]
'''


@pytest.fixture
def ws(tmp_path):
    w = Workspace(tmp_path / "ws")
    (w.root / "app").mkdir(parents=True)
    (w.root / "app/analysis.py").write_text(ORIGINAL, encoding="utf-8")
    return w


def test_the_cuisinescope_edit_is_refused_and_the_file_is_unchanged(ws):
    out = ws.edit("app/analysis.py", BAD_OLD, BAD_NEW, "integrator")
    assert out.startswith("error: NOT saved") and "line 7" in out and "elif gap >= 55" in out
    assert (ws.root / "app/analysis.py").read_text(encoding="utf-8") == ORIGINAL


def test_the_agents_corrected_edit_is_accepted(ws):
    good_new = BAD_NEW.replace("    else:\n        competitors_to_beat = [r[\"name\"] for r in top_competitors]\n", "")
    out = ws.edit("app/analysis.py", BAD_OLD, good_new, "integrator")
    assert out == "edited app/analysis.py"
    compile((ws.root / "app/analysis.py").read_text(encoding="utf-8"), "a.py", "exec")


def test_a_new_python_file_that_does_not_compile_is_refused(ws):
    out = ws.write("app/new.py", "def f(:\n    pass\n", "integrator")
    assert out.startswith("error: NOT saved") and not (ws.root / "app/new.py").exists()
    assert ws.write("app/ok.py", "def f():\n    return 1\n", "integrator").startswith("wrote")


def test_rewriting_a_whole_file_with_a_syntax_error_is_refused(ws):
    out = ws.write("app/analysis.py", ORIGINAL.replace("    else:\n", "    else\n"), "integrator")
    assert out.startswith("error: NOT saved") and (ws.root / "app/analysis.py").read_text(encoding="utf-8") == ORIGINAL


def test_other_files_are_not_checked(ws):
    assert ws.write("frontend/src/App.tsx", "export const x = (", "integrator").startswith("wrote")
    assert ws.write("README.md", "def f(:", "integrator").startswith("wrote")


def test_a_file_that_was_already_broken_can_be_worked_on(ws):
    broken = ORIGINAL.replace("    else:\n", "    else\n")
    (ws.root / "app/analysis.py").write_text(broken, encoding="utf-8")
    still = ws.edit("app/analysis.py", "Differentiate", "Stand out with", "integrator")
    assert still.startswith("edited") and "still does not compile" in still
    fixed = ws.edit("app/analysis.py", "    else\n", "    else:\n", "integrator")
    assert fixed == "edited app/analysis.py"


# ---------- snapshots ----------

def test_restore_puts_back_the_working_version_and_leaves_packages_alone(ws):
    (ws.root / "frontend/node_modules/x").mkdir(parents=True)
    (ws.root / "frontend/node_modules/x/index.js").write_text("pkg", encoding="utf-8")
    (ws.root / "frontend/src").mkdir(parents=True)
    (ws.root / "frontend/src/App.tsx").write_text("good", encoding="utf-8")
    snap = ws.snapshot(ws.root.parent / "snap")
    assert not (snap / "frontend/node_modules").exists()
    (ws.root / "frontend/src/App.tsx").write_text("broken", encoding="utf-8")
    (ws.root / "frontend/src/Extra.css").write_text("added later", encoding="utf-8")
    (ws.root / "app/analysis.py").unlink()
    ws.restore(snap)
    assert (ws.root / "frontend/src/App.tsx").read_text(encoding="utf-8") == "good"
    assert not (ws.root / "frontend/src/Extra.css").exists()
    assert (ws.root / "app/analysis.py").read_text(encoding="utf-8") == ORIGINAL
    assert (ws.root / "frontend/node_modules/x/index.js").read_text(encoding="utf-8") == "pkg"


# ---------- the repair loop ----------

def _setup(tmp_path, monkeypatch, verify_fn):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), NoLLM())
    p = store.create("t")
    p.brief, p.stage = Brief(title="t"), Stage.DEVELOP
    p.plan = {"summary": "", "tasks": [{"id": "api", "title": "backend", "files": ["app/main.py"], "depends_on": [],
                                        "status": "todo"}]}
    root = store.workspace(p.id)
    calls = {"integrator": [], "verify": 0}

    def fake_launch(orch_, p_, stage, round_no, specs, sem=None):
        pairs = []
        for s in specs:
            run = AgentRun(stage=stage, round=round_no, name=s.name, role=s.role, task="")

            async def go(run=run):
                (root / "app").mkdir(exist_ok=True)
                (root / "app/main.py").write_text("app = 1\n", encoding="utf-8")
                run.status = "done"
                return {"summary": "ok"}

            pairs.append((run, asyncio.create_task(go())))
        return pairs

    async def fake_round(orch_, p_, stage, round_no, specs):
        calls["integrator"] += [s for s in specs if s.name.startswith("integrator")]
        return [{"summary": "done"} for _ in specs]

    async def fake_verify(w, project_dir=None):
        calls["verify"] += 1
        ok, out = verify_fn(w, calls)
        return [{"name": "backend import", "cmd": "python -c 'import app.main'", "ok": ok, "output": out}]

    async def no_tests(orch_, p_, w, round_no, **kw):
        return round_no

    monkeypatch.setattr(develop, "launch", fake_launch)
    monkeypatch.setattr(develop, "run_round", fake_round)
    monkeypatch.setattr(develop, "verify", fake_verify)
    monkeypatch.setattr(develop.acceptance, "write_tests", no_tests)
    return orch, p, root, calls


BEFORE_REPAIR = 2  # integrator calls in the normal integration step (3 verifies, 2 fixes) before any repair pass


async def test_it_keeps_repairing_until_the_build_works(tmp_path, monkeypatch):
    # The fix only lands on the 9th repair pass: the old limit of 2 would have given up.
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (
        len(c["integrator"]) >= BEFORE_REPAIR + 9, "SyntaxError: invalid syntax (analysis.py, line 248)"))
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    assert p.plan["integration"]["build_ok"] is True and develop.deployable(p)
    assert len(calls["integrator"]) == BEFORE_REPAIR + 9
    starts = [m.content for m in p.messages if "Repairing it myself" in m.content]
    assert len(starts) == 1 and "up to 12 passes" in starts[0]  # one chat line, not one per pass


async def test_a_failure_that_does_not_change_gets_a_different_approach(tmp_path, monkeypatch):
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (
        len(c["integrator"]) >= BEFORE_REPAIR + 4, "SyntaxError: invalid syntax (analysis.py, line 248)"))
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    repair = calls["integrator"][BEFORE_REPAIR:]
    assert "Earlier attempts" not in repair[0].task and repair[0].max_steps == develop.FIXER_STEPS
    assert all("Earlier attempts" in s.task and "different approach" in s.task and s.max_steps == 40 for s in repair[1:])


async def test_a_failure_that_keeps_changing_is_progress_not_a_rut(tmp_path, monkeypatch):
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (
        len(c["integrator"]) >= BEFORE_REPAIR + 4, f"error number {len(c['integrator'])}"))
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    assert not any("Earlier attempts" in s.task for s in calls["integrator"])


async def test_it_gives_up_honestly_after_12_passes(tmp_path, monkeypatch):
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (False, "ImportError: cannot import name 'x'"))
    await asyncio.wait_for(develop.run(orch, p), timeout=30)
    assert len(calls["integrator"]) == BEFORE_REPAIR + 12
    assert not develop.deployable(p) and "after 12 repair passes" in p.messages[-1].content


async def test_design_fixes_that_break_a_working_build_are_rolled_back(tmp_path, monkeypatch):
    # Works until something writes BROKEN into app/main.py: the design-fix round does exactly that.
    orch, p, root, calls = _setup(tmp_path, monkeypatch, lambda w, c: (
        "BROKEN" not in (w.root / "app/main.py").read_text(encoding="utf-8"), "SyntaxError in app/main.py"))

    async def breaking_ui_review(orch_, p_, w, contracts, checks, round_no):
        (w.root / "app/main.py").write_text("BROKEN\n", encoding="utf-8")
        (w.root / "frontend").mkdir(exist_ok=True)
        (w.root / "frontend/new.css").write_text("x", encoding="utf-8")
        review = {"score": 6.0, "verdict": "fix", "first_impression": "decent", "issues": []}
        return {"rounds": [review], "rechecked": await develop.verify(w, None),
                "skipped": "the build broke after UI fixes and could not be repaired"}, round_no

    monkeypatch.setattr(develop, "ui_review", breaking_ui_review)
    await asyncio.wait_for(develop.run(orch, p), timeout=20)
    assert (root / "app/main.py").read_text(encoding="utf-8") == "app = 1\n" and not (root / "frontend/new.css").exists()
    integ = p.plan["integration"]
    assert integ["build_ok"] is True and develop.deployable(p) and integ["ui_review"]["rolled_back"] is True
    msg = p.messages[-1].content
    assert "rolled them back to the last working version" in msg and "\\n" not in msg  # real line breaks only
