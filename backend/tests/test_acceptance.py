"""Contracts and acceptance tests: binding contracts, protected tests, API tests on a throwaway copy, Playwright
click-through flows, and the integrator -> disputed test -> tester loop."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from pocmaker import acceptance
from pocmaker.domain import Brief, Stage
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop
from pocmaker.store import EventBus, ProjectStore
from pocmaker.workspace import Workspace

CONTRACTS = {
    "entities": [{"name": "Invoice", "fields": {"id": "str", "vendor_gstin": "str", "grand_total": "float"}}],
    "api": [{"method": "POST", "path": "/api/invoices", "request": {"vendor_gstin": "str", "lines": "list"},
             "response": {"id": "str", "grand_total": "float"}}],
    "modules": [{"file": "app/services.py", "exports": ["def total(lines: list[dict]) -> float"]}],
    "ui_actions": [{"screen": "Invoices", "action": "Approve", "calls": "POST /api/invoices/{id}/approve"}],
}


def test_contracts_are_written_binding_and_read_only_for_coders(tmp_path):
    ws = Workspace(tmp_path)
    md = acceptance.install_contracts(ws, {"contracts": CONTRACTS})
    assert "vendor_gstin: str" in md and "`POST /api/invoices`" in md and "Approve" in md
    assert json.loads((tmp_path / "contracts.json").read_text(encoding="utf-8"))["entities"][0]["name"] == "Invoice"
    assert ws.write("CONTRACTS.md", "changed", "t1").startswith("error")
    assert ws.write("tests/acceptance/test_api.py", "x", "integrator").startswith("error")
    assert ws.write("tests/acceptance/test_api.py", "x", "tester").startswith("wrote")
    assert ws.write("app/main.py", "x", "tester").startswith("error")  # the tester writes tests only


def test_coder_prompt_carries_the_contracts(tmp_path):
    p = ProjectStore(tmp_path).create("t")
    p.brief = Brief(title="t")
    p.plan = {"summary": "s", "contracts": CONTRACTS, "tasks": [{"id": "t1", "title": "api", "files": ["app/x.py"]}]}
    prompt = develop._task_prompt(p, p.plan["tasks"][0], Workspace(tmp_path / "ws"), [])
    assert "## Contracts (binding" in prompt and "grand_total: float" in prompt


async def test_missing_contracts_are_generated_before_the_build(tmp_path):
    calls = []

    class LLM:
        async def complete_json(self, role, system, user, **kw):
            calls.append(kw.get("purpose"))
            return CONTRACTS

    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), LLM())
    p = store.create("t")
    p.brief = Brief(title="t")
    p.plan = {"summary": "s", "tasks": [{"id": "t1", "title": "api"}]}
    await acceptance.ensure_contracts(orch, p)
    assert calls == ["plan:contracts"] and p.plan["contracts"]["entities"][0]["name"] == "Invoice"
    await acceptance.ensure_contracts(orch, p)  # already there: no second call
    assert calls == ["plan:contracts"]


def test_tests_are_restored_exactly_as_the_tester_wrote_them(tmp_path):
    ws, pdir = Workspace(tmp_path / "ws"), tmp_path / "proj"
    (ws.root / "tests/acceptance").mkdir(parents=True)
    (ws.root / "tests/acceptance/test_api.py").write_text("def test_real(): assert 1 + 1 == 2\n", encoding="utf-8")
    acceptance.snapshot(ws, pdir)
    # Something (a shell command, an agent) weakens the test...
    (ws.root / "tests/acceptance/test_api.py").write_text("def test_real(): pass\n", encoding="utf-8")
    (ws.root / "tests/acceptance/extra.py").write_text("x", encoding="utf-8")
    assert acceptance.restore(ws, pdir)
    assert "1 + 1 == 2" in (ws.root / "tests/acceptance/test_api.py").read_text(encoding="utf-8")
    assert not (ws.root / "tests/acceptance/extra.py").exists()


# ---------- the API tests really run, on a copy ----------

APP = '''
import json, pathlib
from fastapi import FastAPI
app = FastAPI()
DB = pathlib.Path("data/db.json")

@app.post("/api/invoices")
def create(body: dict):
    rows = json.loads(DB.read_text()) if DB.exists() else []
    total = sum(l["qty"] * l["price"] for l in body["lines"])
    row = {"id": str(len(rows) + 1), "vendor_gstin": body["vendor_gstin"], TOTAL_FIELD: total}
    rows.append(row)
    DB.write_text(json.dumps(rows))
    return row
'''

API_TEST = '''
from fastapi.testclient import TestClient
from app.main import app

def test_user_can_create_an_invoice_with_its_total():
    r = TestClient(app).post("/api/invoices", json={"vendor_gstin": "29AAA", "lines": [{"qty": 2, "price": 50.0}]})
    assert r.status_code == 200
    assert r.json()["grand_total"] == 100.0
'''


def _poc(tmp_path: Path, total_field: str) -> Workspace:
    ws = Workspace(tmp_path / "ws")
    (ws.root / "app").mkdir(parents=True)
    (ws.root / "app/__init__.py").write_text("", encoding="utf-8")
    (ws.root / "app/main.py").write_text(APP.replace("TOTAL_FIELD", repr(total_field)), encoding="utf-8")
    (ws.root / "data").mkdir()
    (ws.root / "data/db.json").write_text("[]", encoding="utf-8")
    (ws.root / "tests/acceptance").mkdir(parents=True)
    (ws.root / acceptance.API_TESTS).write_text(API_TEST, encoding="utf-8")
    ws.ro_binds = [Path(sys.executable).parent.parent]  # PoC Studio's venv stands in for the POC's (sandbox: read-only)
    return ws


async def test_api_tests_catch_a_field_name_mismatch_and_never_touch_real_data(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "venv_python", lambda root: Path(sys.executable))  # PoC Studio's venv has fastapi
    bad = await acceptance.api_check(_poc(tmp_path / "bad", "total"))  # the coder guessed "total"
    assert bad["ok"] is False and "grand_total" in bad["output"] and "1 failed" in bad["output"]
    ws = _poc(tmp_path / "good", "grand_total")
    good = await acceptance.api_check(ws)
    assert good["ok"] is True and "1 passed" in good["output"]
    assert (ws.root / "data/db.json").read_text(encoding="utf-8") == "[]"  # the test wrote to a throwaway copy


# ---------- UI flows with Playwright ----------

UI_APP = '''
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
app = FastAPI()
PAGE = """<!doctype html><html><body>
<h1>Invoices</h1>
<label for="v">Vendor</label><input id="v">
<button onclick="fetch('/api/ok').then(r => r.json()).then(d => {document.getElementById('out').textContent = 'Approved ' + document.getElementById('v').value})">Approve</button>
<button onclick="fetch('/api/boom')">Extract</button>
<p id="out"></p></body></html>"""

@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE

@app.get("/api/ok")
def ok():
    return {"ok": True}

@app.get("/api/boom")
def boom():
    raise HTTPException(500, "extract failed")
'''


def _browser_available() -> bool:
    async def probe():
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            try:
                b = await pw.chromium.launch(channel="chrome", headless=True)
            except Exception:
                b = await pw.chromium.launch(headless=True)
            await b.close()

    try:
        asyncio.run(probe())
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _browser_available(), reason="no Chrome/Chromium for Playwright on this machine")
async def test_ui_flows_catch_a_500_and_a_missing_button(tmp_path, monkeypatch):
    ws = Workspace(tmp_path / "ws")
    (ws.root / "app").mkdir(parents=True)
    (ws.root / "app/__init__.py").write_text("", encoding="utf-8")
    (ws.root / "app/main.py").write_text(UI_APP, encoding="utf-8")
    (ws.root / "frontend").mkdir()
    (ws.root / "frontend/package.json").write_text("{}", encoding="utf-8")
    (ws.root / "tests/acceptance").mkdir(parents=True)
    flows = {"flows": [
        {"name": "approve an invoice", "steps": [{"do": "goto", "path": "/"}, {"do": "fill", "label": "Vendor", "value": "Acme"},
                                                 {"do": "click", "text": "Approve"}, {"do": "expect_text", "text": "Approved Acme"}]},
        {"name": "extract", "steps": [{"do": "goto", "path": "/"}, {"do": "click", "text": "Extract"}, {"do": "wait", "ms": 500}]},
        {"name": "reject", "steps": [{"do": "goto", "path": "/"}, {"do": "click", "text": "Reject"}]},
    ]}
    (ws.root / acceptance.UI_FLOWS).write_text(json.dumps(flows), encoding="utf-8")
    monkeypatch.setattr(acceptance, "venv_python", lambda root: Path(sys.executable))
    monkeypatch.setattr(acceptance, "STEP_TIMEOUT_MS", 2000)
    check = await acceptance.ui_check(ws, tmp_path / "shots")
    by_name = {f["name"]: f for f in check["flows"]}
    assert check["ok"] is False and check["output"].startswith("1/3 flows passed")
    assert by_name["approve an invoice"]["ok"]
    assert not by_name["extract"]["ok"] and "GET /api/boom -> 500" in by_name["extract"]["error"]
    assert not by_name["reject"]["ok"] and "Reject" in by_name["reject"]["error"]
    assert (tmp_path / "shots" / by_name["reject"]["screenshot"]).is_file()


# ---------- the build loop: tester -> checks -> integrator disputes -> tester re-check ----------

async def test_disputed_test_goes_back_to_the_tester_then_the_integrator(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), None)
    orch.settings = orch.settings.model_copy(update={"ui_review_rounds": 0, "integrate_iterations": 2})
    p = store.create("t")
    p.brief = Brief(title="t")
    p.stage = Stage.DEVELOP
    p.plan = {"summary": "", "contracts": CONTRACTS, "tasks": [{"id": "t1", "files": ["app/main.py"], "status": "done"}]}
    ws = Workspace(store.workspace(p.id))
    (ws.root / "app").mkdir(parents=True)
    events: list[str] = []
    verdicts = iter([False, False, True])  # acceptance fails twice, passes after the tester fixed its test

    async def fake_round(orch_, p_, stage, round_no, specs):
        name = specs[0].name
        events.append(name.split(":")[0] + (":" + name.split(":")[1] if name.startswith("tester:") else ""))
        if name.startswith("tester"):
            (ws.root / "tests/acceptance").mkdir(parents=True, exist_ok=True)
            (ws.root / acceptance.API_TESTS).write_text("# tests\n", encoding="utf-8")
            assert "run" not in {t.name for t in specs[0].tools}  # no shell: it can't run tests on real data
            if "disputes" in name:
                assert "uses total, brief says grand_total" in specs[0].task
            return [{"summary": "ok"}]
        return [{"fixed": [], "disputed": [{"test": "test_total", "reason": "uses total, brief says grand_total"}]}]

    async def fake_verify(ws_, project_dir=None):
        assert acceptance.restore(ws_, project_dir)  # verify always runs the tester's snapshot
        ok = next(verdicts)
        events.append(f"verify:{'pass' if ok else 'fail'}")
        return [{"name": "backend import", "cmd": "", "ok": True, "output": ""},
                {"name": "acceptance (api)", "cmd": "", "ok": ok, "output": "1 failed" if not ok else "1 passed"}]

    monkeypatch.setattr(acceptance, "run_round", fake_round)
    monkeypatch.setattr(develop, "run_round", fake_round)
    monkeypatch.setattr(develop, "verify", fake_verify)
    await develop.run(orch, p)
    assert events == ["tester", "verify:fail", "integrator", "verify:fail",
                      "tester:disputes", "verify:pass"]
    assert p.plan["integration"]["status"] == "working"
    assert (store.dir(p.id) / "acceptance" / "test_api.py").is_file()
