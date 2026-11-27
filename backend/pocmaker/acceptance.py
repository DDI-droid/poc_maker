"""Contracts and acceptance tests: the build is judged by what the POC does, not only by whether it compiles.

Contracts. Parallel coding agents used to publish their interfaces only after finishing, so a consumer written in
the same wave guessed names and shapes (`vendor_gstin` vs `gstin`, `grand_total` vs `total`). The plan now fixes the
contracts up front (entities and their exact field names, API routes with request/response shapes, cross-module
signatures, and which UI action calls which route). They are written to CONTRACTS.md / contracts.json in the
workspace, read-only for everyone but the planner, and every coder prompt carries them.

Acceptance tests. After the build a tester agent writes, from the brief, the acceptance criteria, the contracts and
the user's files (not from the code):
- tests/acceptance/test_api.py: pytest + FastAPI TestClient, the main flows end to end;
- tests/acceptance/ui_flows.json: browser click-throughs as data, which PoC Studio itself runs with Playwright (no
  agent-written code runs in PoC Studio's process).
Both run on a throwaway copy of the workspace, so tests may create and change data. The tests are snapshotted outside
the workspace and restored before every run: the integrator fixes the app, it cannot bend the tests (it can dispute
one, and the tester then re-checks it against the brief).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from .agents import AgentSpec, run_round
from .domain import Project, Stage
from .workspace import Workspace

if TYPE_CHECKING:
    from .orchestrator import Orchestrator

log = logging.getLogger(__name__)

TESTS_DIR = "tests/acceptance"
API_TESTS = f"{TESTS_DIR}/test_api.py"
UI_FLOWS = f"{TESTS_DIR}/ui_flows.json"
MAX_FLOWS = 6
MAX_STEPS = 30
STEP_TIMEOUT_MS = 8000

# ---------- contracts ----------

CONTRACTS_PROMPT = """You are the plan agent of PoC Studio. Several coding agents will build the plan below in parallel
and must fit together without talking to each other. Write the binding contracts they all follow:
- entities: every data object that crosses a module or the API, with EXACT field names and types (snake_case);
- api: every route the frontend or a test calls: method, path, request body (or null), response shape, error shape;
- modules: functions/classes one backend module provides to another: file and exact signature;
- ui_actions: each primary UI action (button/form) -> the route it calls and what the user then sees.
Use the same names everywhere (one name per concept). Keep it complete but compact.
JSON: {"entities": [{"name": "...", "fields": {"field": "type"}}], "api": [{"method": "GET|POST|PUT|PATCH|DELETE",
"path": "/api/...", "request": {...} | null, "response": {...}, "errors": "..."}], "modules": [{"file": "app/x.py",
"exports": ["def f(a: str) -> dict"]}], "ui_actions": [{"screen": "...", "action": "...", "calls": "POST /api/...",
"then": "..."}]}"""


def has_contracts(plan: dict[str, Any]) -> bool:
    c = plan.get("contracts") or {}
    return isinstance(c, dict) and bool(c.get("api") or c.get("entities"))


def normalise_contracts(raw: Any) -> dict[str, list]:
    c = raw if isinstance(raw, dict) else {}
    return {k: [x for x in (c.get(k) or []) if isinstance(x, (dict, str))] for k in ("entities", "api", "modules", "ui_actions")}


async def ensure_contracts(orch: "Orchestrator", p: Project) -> None:
    """The planner usually writes the contracts with the plan; if it didn't, ask for them once (wave 0)."""
    plan = p.plan or {}
    if has_contracts(plan):
        plan["contracts"] = normalise_contracts(plan["contracts"])
        return
    orch.status(p, "Fixing the contracts every coding agent will follow (routes, field names, signatures)...")
    brief = json.dumps(p.brief.model_dump() if p.brief else {})[:4000]
    tasks = json.dumps([{k: t.get(k) for k in ("id", "title", "description", "files")} for t in plan.get("tasks", [])])
    try:
        out = await orch.llm.complete_json(
            "planner", CONTRACTS_PROMPT,
            f"## Brief\n{brief}\n\n## Plan\n{plan.get('summary', '')}\nUI: {json.dumps(plan.get('ui'))[:2500]}\n"
            f"Acceptance: {json.dumps(plan.get('acceptance', []))[:2000]}\n\n## Tasks\n{tasks[:9000]}",
            purpose="plan:contracts")
    except Exception as e:  # contracts help a lot, but a failure here must not stop the build
        log.warning("contracts generation failed: %s", e)
        out = {}
    plan["contracts"] = normalise_contracts(out)


def _fmt(x: Any) -> str:
    return x if isinstance(x, str) else json.dumps(x, separators=(", ", ": "))


def contracts_markdown(contracts: dict[str, Any]) -> str:
    c = normalise_contracts(contracts)
    if not any(c.values()):
        return ""
    out = ["# Contracts (binding)", "",
           "Every module, route and component uses exactly these names, paths and shapes. If one is wrong or missing,",
           "follow it as far as possible and report it in your finish notes (`needs`); never invent a variant.", ""]
    if c["entities"]:
        out.append("## Entities")
        for e in c["entities"]:
            if isinstance(e, dict):
                fields = e.get("fields") or {}
                body = ", ".join(f"{k}: {v}" for k, v in fields.items()) if isinstance(fields, dict) else _fmt(fields)
                out.append(f"- **{e.get('name', '?')}**: {body}")
            else:
                out.append(f"- {e}")
        out.append("")
    if c["api"]:
        out.append("## API")
        for a in c["api"]:
            if isinstance(a, dict):
                line = f"- `{str(a.get('method', 'GET')).upper()} {a.get('path', '?')}`"
                if a.get("request") is not None:
                    line += f" request {_fmt(a['request'])}"
                line += f" -> {_fmt(a.get('response', {}))}"
                if a.get("errors"):
                    line += f"; errors: {_fmt(a['errors'])}"
                out.append(line)
            else:
                out.append(f"- {a}")
        out.append("")
    if c["modules"]:
        out.append("## Modules")
        for m in c["modules"]:
            if isinstance(m, dict):
                out.append(f"- `{m.get('file', '?')}`: " + "; ".join(f"`{x}`" for x in m.get("exports", [])))
            else:
                out.append(f"- {m}")
        out.append("")
    if c["ui_actions"]:
        out.append("## UI actions")
        for u in c["ui_actions"]:
            if isinstance(u, dict):
                out.append(f"- {u.get('screen', '?')} / {u.get('action', '?')} -> `{u.get('calls', '-')}`"
                           + (f" -> {u['then']}" if u.get("then") else ""))
            else:
                out.append(f"- {u}")
    return "\n".join(out).rstrip() + "\n"


def protect(ws: Workspace) -> None:
    """Contracts belong to the planner, acceptance tests to the tester; the tester writes nothing else."""
    ws.protected.update({"CONTRACTS.md": "planner", "contracts.json": "planner", TESTS_DIR + "/": "tester"})
    ws.confine["tester"] = (TESTS_DIR + "/",)


def install_contracts(ws: Workspace, plan: dict[str, Any]) -> str:
    """Write CONTRACTS.md + contracts.json into the workspace; returns the markdown ('' when there are none)."""
    md = contracts_markdown(plan.get("contracts") or {})
    if md:
        (ws.root / "CONTRACTS.md").write_text(md, encoding="utf-8")
        (ws.root / "contracts.json").write_text(json.dumps(normalise_contracts(plan["contracts"]), indent=1),
                                                encoding="utf-8")
    protect(ws)
    return md


# ---------- the tester agent ----------

TESTER = f"""You are the QA engineer of PoC Studio. Write acceptance tests that prove the POC does what the brief
promises, from the user's point of view. Test against the brief, the acceptance criteria and the contracts, NOT
against the code: other agents wrote the code in parallel and it may not match; your tests are how we find out.
Read the code only to learn how the app starts and where it keeps data, never to copy its current behaviour as the
expected result. You may write only under {TESTS_DIR}/. Don't run the tests: PoC Studio runs them on a throwaway copy.

Write two files:
1. {API_TESTS}: pytest + `from fastapi.testclient import TestClient` + `from app.main import app`. Cover every route
   in the contracts and the main user flows end to end (e.g. upload/create -> process -> list -> act -> state
   changed), with the exact field names from the contracts. Where the brief is about the user's files, use them as
   inputs (open them by path under data/uploads/). Assert status codes, field names and types, and the business
   result (computed totals, flags, state changes) with expected values derived from the brief and the input files.
   Each test is independent and named for what the user can do (test_user_can_approve_an_invoice). The tests run on a
   throwaway copy of the workspace, so they may create and change data freely. AI features run without a key: assert
   the clear JSON "add your key" message, never a 500.
2. {UI_FLOWS}: browser click-throughs of the main flows, as data (PoC Studio runs them with Playwright):
   {{"flows": [{{"name": "...", "steps": [...]}}]}} with steps
   {{"do": "goto", "path": "/"}}
   {{"do": "click", "text": "<visible button or link text>"}}  (or "label" / "placeholder" / "testid" / "selector")
   {{"do": "fill", "label": "<field label>", "value": "..."}}  (or "placeholder" / "selector")
   {{"do": "select", "label": "...", "option": "<visible option>"}}
   {{"do": "upload", "label": "...", "file": "data/uploads/<file>"}}  (or "selector")
   {{"do": "expect_text", "text": "..."}}   {{"do": "expect_no_text", "text": "..."}}   {{"do": "wait", "ms": 1000}}
   2-{MAX_FLOWS} flows, each the path a real user takes to get the POC's main value, using the visible texts the UI
   spec and the contracts' ui_actions name. Any API call answering 5xx fails the flow.
Deterministic only: no network, no sleeps over 3 s, no dependence on test order.
Finish with: {{"summary": "...", "api_tests": <count>, "flows": <count>, "covers": ["<brief requirement> -> <test>"]}}"""


def _snapshot_dir(project_dir: Path) -> Path:
    return project_dir / "acceptance"


def snapshot(ws: Workspace, project_dir: Path) -> None:
    src = ws.root / TESTS_DIR
    dst = _snapshot_dir(project_dir)
    if dst.exists():
        shutil.rmtree(dst)
    if src.is_dir():
        shutil.copytree(src, dst)


def restore(ws: Workspace, project_dir: Path) -> bool:
    """Put the tester's tests back exactly as written (whatever happened to tests/ since). False if there are none."""
    src = _snapshot_dir(project_dir)
    if not src.is_dir():
        return False
    dst = ws.root / TESTS_DIR
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return True


def _tester_context(orch: "Orchestrator", p: Project, ws: Workspace) -> str:
    from .stages.develop import files_index

    plan = p.plan or {}
    return (
        f"## Brief\n{json.dumps(p.brief.model_dump() if p.brief else {}, indent=1)[:5000]}\n\n"
        f"## Acceptance criteria (from the plan)\n{json.dumps(plan.get('acceptance', []), indent=1)[:3000]}\n\n"
        f"## UI spec\n{json.dumps(plan.get('ui'))[:2500]}\n\n"
        f"## Contracts\n{contracts_markdown(plan.get('contracts') or {})[:7000] or '(none: read the routes from app/)'}\n\n"
        + (f"## User's files\n{idx}\n\n" if (idx := files_index(p, limit=40)) else "")
        + f"## Workspace files\n{json.dumps([f for f in ws.tree() if not f.startswith('data/uploads/')][:200])}\n\n"
    )


async def write_tests(orch: "Orchestrator", p: Project, ws: Workspace, round_no: int, *,
                      changes: list[str] | None = None, disputes: list[dict[str, Any]] | None = None,
                      failing: str = "") -> int:
    """Run the tester agent (first build, after change requests, or to settle disputed tests). Returns round_no."""
    protect(ws)
    project_dir = orch.store.dir(p.id)
    exists = restore(ws, project_dir)
    if exists and not changes and not disputes:
        return round_no
    if disputes:
        mode = ("## The integrator disputes these tests\n" + "\n".join(
            f"- {d.get('test', '?')}: {d.get('reason', '')}" for d in disputes)
            + (f"\n\n## Current failures\n{failing[-3000:]}" if failing else "")
            + "\n\nRe-check each disputed test against the brief and the contracts. Fix the test if it contradicts "
              "them; keep it unchanged if the app is what's wrong. Say which and why in your summary.")
        orch.status(p, f"Tester re-checking {len(disputes)} disputed test(s) against the brief...")
    elif exists:
        mode = ("## New changes were built\n" + "\n".join(f"- {c}" for c in changes or [])
                + "\n\nAdd or update tests for these changes; keep the other tests unless a change makes them obsolete.")
        orch.status(p, "Tester adding acceptance tests for your changes...")
    else:
        mode = "Write the acceptance tests now."
        orch.status(p, "Tester agent writing acceptance tests from the brief and contracts...")
    round_no += 1
    spec = AgentSpec(name="tester" + (":disputes" if disputes else ":changes" if exists else ""), role="coder",
                     system=TESTER, task=_tester_context(orch, p, ws) + mode,
                     tools=ws.tools("tester", allow_shell=False), max_steps=20,
                     result_hint='{"summary": "...", "api_tests": 0, "flows": 0, "covers": [...]}')
    [res] = await run_round(orch, p, Stage.DEVELOP, round_no, [spec])
    snapshot(ws, project_dir)
    plan = p.plan if p.plan is not None else {}
    plan["acceptance_tests"] = {"summary": str(res.get("summary", ""))[:600], "covers": res.get("covers", [])[:40],
                                "api": (ws.root / API_TESTS).is_file(), "flows": (ws.root / UI_FLOWS).is_file()}
    orch.save(p)
    return round_no


# ---------- running them ----------

def venv_python(root: Path) -> Path | None:
    for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
        if (root / rel).exists():
            return root / rel
    return None


def scratch_copy(root: Path) -> Path:
    """A throwaway copy of the workspace without heavy, rebuildable folders (tests may change data freely)."""
    tmp = Path(tempfile.mkdtemp(prefix="pocmaker-accept-"))
    dst = tmp / "ws"
    skip = {"node_modules", ".venv", ".git", "__pycache__", ".pytest_cache"}
    shutil.copytree(root, dst, ignore=lambda d, names: [n for n in names if n in skip])
    return dst


def _summary_line(out: str) -> str:
    m = re.findall(r"=+ (.*(?:passed|failed|error).*?) =+", out)
    return m[-1] if m else ""


async def api_check(ws: Workspace) -> dict[str, Any] | None:
    if not (ws.root / API_TESTS).is_file():
        return None
    py = venv_python(ws.root)
    if py is None:
        return {"name": "acceptance (api)", "cmd": f"pytest {API_TESTS}", "ok": False,
                "output": "no .venv: the python deps check must pass first"}
    pyq = f'"{py.as_posix()}"'
    install = await ws.run(f"uv pip install -q --python {pyq} pytest httpx", timeout=300)
    if not install.startswith("exit 0"):
        return {"name": "acceptance (api)", "cmd": "uv pip install pytest httpx", "ok": False, "output": install[-2000:]}
    copy = await asyncio.to_thread(scratch_copy, ws.root)
    try:
        cmd = f"{pyq} -m pytest -q --tb=short -rf --no-header -p no:cacheprovider {API_TESTS}"
        runner = Workspace(copy)
        runner.ro_binds = [py.parent.parent]  # the real workspace's .venv (read-only inside the sandbox)
        out = await runner.run(cmd, timeout=600)
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)
    ok = out.startswith("exit 0")
    head = _summary_line(out)
    return {"name": "acceptance (api)", "cmd": cmd.replace(pyq, ".venv/bin/python"), "ok": ok,
            "output": (f"{head}\n" if head else "") + out[-5000:]}


async def ui_check(ws: Workspace, shots_dir: Path) -> dict[str, Any] | None:
    flows_file = ws.root / UI_FLOWS
    if not flows_file.is_file() or not (ws.root / "frontend" / "package.json").exists():
        return None
    try:
        flows = json.loads(flows_file.read_text(encoding="utf-8")).get("flows") or []
    except (json.JSONDecodeError, AttributeError) as e:
        return {"name": "acceptance (ui flows)", "cmd": UI_FLOWS, "ok": False, "output": f"invalid flows file: {e}"}
    flows = [f for f in flows if isinstance(f, dict) and isinstance(f.get("steps"), list)][:MAX_FLOWS]
    if not flows:
        return None
    from .stages.develop import serve

    copy = await asyncio.to_thread(scratch_copy, ws.root)
    try:
        async with serve(Workspace(copy), python=venv_python(ws.root)) as url:
            results = await run_flows(url, flows, copy, shots_dir)
    except Exception as e:
        log.exception("ui flows failed to run")
        return {"name": "acceptance (ui flows)", "cmd": UI_FLOWS, "ok": False,
                "output": f"could not run the flows: {type(e).__name__}: {str(e)[:300]}"}
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)
    lines = []
    for r in results:
        if r["ok"]:
            lines.append(f"PASS {r['name']} ({r['steps']} steps)")
        else:
            lines.append(f"FAIL {r['name']}: step {r.get('failed_step')} {json.dumps(r.get('step'))}: {r.get('error')}")
        if r.get("console"):
            lines.append("  console errors: " + " | ".join(r["console"][:3]))
    passed = sum(r["ok"] for r in results)
    return {"name": "acceptance (ui flows)", "cmd": f"(Playwright click-through of {UI_FLOWS})",
            "ok": passed == len(results), "output": f"{passed}/{len(results)} flows passed\n" + "\n".join(lines),
            "flows": results}


# ---------- Playwright flow runner ----------

def _target(step: dict[str, Any]) -> str:
    return ", ".join(f"{k}={step[k]!r}" for k in ("text", "label", "placeholder", "testid", "selector") if step.get(k))


async def _locate(page: Any, step: dict[str, Any], roles: tuple[str, ...] = (), visible: bool = True,
                  fallback: str | None = None) -> Any:
    cands = []
    if step.get("testid"):
        cands.append(page.get_by_test_id(str(step["testid"])))
    if step.get("selector"):
        cands.append(page.locator(str(step["selector"])))
    if step.get("label"):
        cands.append(page.get_by_label(str(step["label"]), exact=False))
    if step.get("placeholder"):
        cands.append(page.get_by_placeholder(str(step["placeholder"]), exact=False))
    if step.get("text"):
        cands += [page.get_by_role(r, name=str(step["text"]), exact=False) for r in roles]
        cands.append(page.get_by_text(str(step["text"]), exact=False))
    if fallback:
        cands.append(page.locator(fallback))
    if not cands:
        raise ValueError("the step names no target (text, label, placeholder, testid or selector)")
    for _ in range(STEP_TIMEOUT_MS // 250):
        for c in cands:
            n = await c.count()
            for i in range(min(n, 5)):
                el = c.nth(i)
                if not visible or await el.is_visible():
                    return el
        await page.wait_for_timeout(250)
    raise LookupError(f"no {'visible ' if visible else ''}element matches {_target(step) or fallback}")


async def _do(page: Any, base: str, step: dict[str, Any], files_root: Path) -> None:
    do = str(step.get("do", "")).lower()
    if do == "goto":
        await page.goto(urljoin(base, str(step.get("path") or "/")), wait_until="networkidle", timeout=20000)
    elif do == "click":
        el = await _locate(page, step, roles=("button", "link", "tab", "menuitem", "checkbox", "radio"))
        await el.click(timeout=STEP_TIMEOUT_MS)
        try:
            await page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
    elif do == "fill":
        el = await _locate(page, step, roles=("textbox", "searchbox", "spinbutton"))
        await el.fill(str(step.get("value", "")), timeout=STEP_TIMEOUT_MS)
    elif do == "select":
        el = await _locate(page, step, roles=("combobox", "listbox"))
        option = str(step.get("option", ""))
        try:
            await el.select_option(label=option, timeout=STEP_TIMEOUT_MS)
        except Exception:
            await el.select_option(value=option, timeout=STEP_TIMEOUT_MS)
    elif do == "upload":
        path = (files_root / str(step.get("file", ""))).resolve()
        if not path.is_relative_to(files_root.resolve()) or not path.is_file():
            raise FileNotFoundError(f"upload file not found in the workspace: {step.get('file')}")
        el = await _locate(page, step, visible=False, fallback="input[type=file]")
        await el.set_input_files(str(path), timeout=STEP_TIMEOUT_MS)
        try:
            await page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
    elif do == "expect_text":
        await _locate(page, {"text": step.get("text", "")})
    elif do == "expect_no_text":
        await page.wait_for_timeout(300)
        loc = page.get_by_text(str(step.get("text", "")), exact=False)
        for i in range(min(await loc.count(), 5)):
            if await loc.nth(i).is_visible():
                raise AssertionError(f"text {step.get('text')!r} is visible but should not be")
    elif do == "wait":
        await page.wait_for_timeout(min(int(step.get("ms", 500)), 3000))
    else:
        raise ValueError(f"unknown step {do!r}")


async def run_flows(url: str, flows: list[dict[str, Any]], files_root: Path, shots_dir: Path) -> list[dict[str, Any]]:
    """Run click-through flows against a running app. A flow fails on a failed step or any 5xx API response."""
    from playwright.async_api import async_playwright

    shots_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = await pw.chromium.launch(headless=True)
        try:
            for n, flow in enumerate(flows, 1):
                name = str(flow.get("name") or f"flow {n}")[:80]
                steps = [s for s in flow.get("steps", []) if isinstance(s, dict)][:MAX_STEPS]
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                api_errors: list[str] = []
                console: list[str] = []
                page.on("response", lambda r, errs=api_errors: r.status >= 500 and "/api/" in r.url and errs.append(
                    f"{r.request.method} {urlparse(r.url).path} -> {r.status}"))
                page.on("console", lambda m, c=console: m.type == "error" and c.append(m.text[:200]))
                page.on("pageerror", lambda e, c=console: c.append(str(e)[:200]))
                res: dict[str, Any] = {"name": name, "ok": True, "steps": len(steps)}
                if not steps or str(steps[0].get("do")) != "goto":
                    await page.goto(url, wait_until="networkidle", timeout=20000)
                for i, step in enumerate(steps, 1):
                    try:
                        await asyncio.wait_for(_do(page, url, step, files_root), timeout=30)
                    except Exception as e:
                        res.update(ok=False, failed_step=i, step=step, error=f"{type(e).__name__}: {str(e).splitlines()[0][:240]}")
                        break
                    if api_errors:
                        res.update(ok=False, failed_step=i, step=step, error="API error: " + "; ".join(api_errors[:3]))
                        break
                if res["ok"] and api_errors:
                    res.update(ok=False, failed_step=len(steps), error="API error: " + "; ".join(api_errors[:3]))
                if console:
                    res["console"] = console[:5]
                if not res["ok"]:
                    shot = shots_dir / f"flow{n}-failed.png"
                    try:
                        await page.screenshot(path=str(shot))
                        res["screenshot"] = shot.name
                    except Exception:
                        pass
                results.append(res)
                await page.close()
        finally:
            await browser.close()
    return results


def acceptance_failed(checks: list[dict[str, Any]]) -> bool:
    return any(c["name"].startswith("acceptance") and not c["ok"] for c in checks)


def is_build_check(c: dict[str, Any]) -> bool:
    return not c["name"].startswith("acceptance")


__all__ = ["ensure_contracts", "install_contracts", "contracts_markdown", "protect", "write_tests", "api_check",
           "ui_check", "run_flows", "snapshot", "restore", "TESTS_DIR", "acceptance_failed", "is_build_check"]
