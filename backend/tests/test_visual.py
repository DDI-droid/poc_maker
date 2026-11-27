"""Unstyled-class build check and duplicate-task protection in the develop stage."""

from types import SimpleNamespace as NS

from pocmaker import visual
from pocmaker.stages import develop


def _frontend(tmp_path, tsx: str, css: str, pkg: str = '{"dependencies": {"react": "19"}}'):
    fe = tmp_path / "frontend"
    (fe / "src").mkdir(parents=True)
    (fe / "package.json").write_text(pkg)
    (fe / "src" / "App.tsx").write_text(tsx)
    (fe / "src" / "App.css").write_text(css)
    return fe


def test_unstyled_classes_fail_the_build(tmp_path):
    tsx = ('<div className="shell"><header className={`topbar ${open ? "is-open" : ""}`}>'
           '<b className="brand">x</b><i className="a"/><i className="b"/><i className="c"/><i className="d"/></header></div>')
    fe = _frontend(tmp_path, tsx, ".shell{display:grid} /* .brand{} */ .topbar{}")
    check = visual.unstyled_check(fe)
    assert check["ok"] is False
    assert "brand" in check["output"] and "src/App.tsx" in check["output"]
    assert "shell" not in check["output"].split("App.tsx:")[1]


def test_styled_classes_pass_and_frameworks_are_skipped(tmp_path):
    fe = _frontend(tmp_path, '<div className="shell card">x</div>', ".shell{} .card{}")
    assert visual.unstyled_check(fe)["ok"] is True
    tw = _frontend(tmp_path / "tw", '<div className="flex p-4">x</div>', "", pkg='{"devDependencies": {"tailwindcss": "4"}}')
    assert visual.unstyled_check(tw) is None


async def test_absorb_skips_tasks_that_duplicate_pending_work():
    plan = {"tasks": [
        {"id": "t2", "title": "Market API", "files": ["app/market.py"], "status": "todo"},
        {"id": "t5", "title": "Theme", "files": ["frontend/src/theme.css"], "status": "done"},
    ]}
    reply = {"reply": "", "tasks": [
        {"id": "t2", "title": "Market API", "files": ["app/market.py"]},           # same task again
        {"id": "x1", "title": "Rework market", "files": ["app/market.py"]},        # files still pending
        {"id": "x2", "title": "Theme follow-up", "files": ["frontend/src/theme.css"]},  # edit to a done task: ok
    ]}

    async def complete_json(*a, **k):
        return reply

    orch = NS(llm=NS(complete_json=complete_json), save=lambda *a, **k: None, say=lambda *a, **k: None,
              bus=NS(publish=lambda *a, **k: None))
    p = NS(plan=plan, id="poc_t")
    added = await develop._absorb(orch, p, [], ["[t1] need market changes"], 0)
    assert added == 1
    assert [t["id"] for t in plan["tasks"]] == ["t2", "t5", "x2"]
