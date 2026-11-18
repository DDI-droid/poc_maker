"""Develop: rounds of parallel coding agents execute the plan in the project workspace.

Scheduling
- Each round launches every task whose dependencies are finished (failed deps count as finished so the build
  keeps moving; the integrator repairs later).
- A round ends when each launched agent is done, failed, or *waiting on a blocking user question*. Waiting agents
  are carried over and finish in a later round once answered, so one question never stalls unrelated work.
- Between rounds the orchestrator folds in user messages (change requests, answers that imply more work) and
  follow-up requests from agents (`needs`) as new tasks.
- Finally an integrator agent installs, builds and smoke-tests the POC and fixes what breaks.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from typing import TYPE_CHECKING, Any

from ..agents import AgentSpec, launch, run_round
from ..domain import AgentRun, Project, Stage
from ..workspace import Workspace
from .deploy import free_port

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

MAX_EXTRA_TASKS = 8
FINISHED = {"done", "failed"}

CODER = """You are a senior engineer on POC Maker's build team, one of several coding agents working in parallel
on the same workspace. Implement YOUR task completely: real, working code, no placeholders, no TODOs, no
"implement later". Use realistic sample data where real data is missing. Make the UI genuinely good-looking
(consistent theme, spacing, typography, empty and loading states).

Project layout (fixed): app/main.py (FastAPI `app`, API under /api, serves frontend/dist at /), app/*.py modules,
requirements.txt, frontend/ (Vite + React + TS, `npm run build` -> frontend/dist), data/ (seed data), README.md.
Imports between backend modules use the `app.` package (e.g. `from app.services import x`); add app/__init__.py
if your task owns the package root.

Rules:
- Work efficiently: read only the files you depend on, then write your files with write_file early. Writing your
  owned files is the job; an agent that only reads has failed.
- Write only the files your task owns (listed below) plus new files no other task owns.
- Other tasks build the rest in parallel: follow the plan's file layout and the published interfaces exactly so
  everything fits together. Read existing files before depending on them.
- Prefer small, dependable dependencies; pin versions in requirements.txt / package.json.
- Check your work when possible (e.g. `python -m py_compile <file>`); don't start long-running servers.
- If you truly need a decision from the user, use ask_user (blocking only if you cannot proceed at all).
Finish with: {"summary": "...", "files": ["..."], "interfaces": "<routes, exports, env vars others rely on>",
"needs": ["<changes needed in files you don't own, if any>"]}"""

INTEGRATOR = """You are the integration engineer of POC Maker. The build was verified and some checks failed; the
failing commands and their output are below. Find the root cause of each failure and fix it by editing files
(you may edit any file). Typical causes: missing dependency in requirements.txt or package.json, wrong import
path (backend modules import via `app.`), missing app/__init__.py, mismatched names between modules, TypeScript
errors. Re-run the failing command with the run tool to confirm your fix. Keep the fixed layout: app/main.py,
requirements.txt, frontend/ (build -> frontend/dist).
Finish with: {"summary": "...", "fixed": ["..."]}"""

ABSORB = """You are the orchestrator of POC Maker during the build. The user sent new messages, and/or agents
reported follow-up needs. Turn them into new build tasks (or none if nothing needs changing). Each task is one
coding agent's job and must list the files it owns.
JSON: {"reply": "<one short sentence to the user, or empty>", "tasks": [{"id": "x1", "title": "...",
"area": "frontend|backend|data|ai|infra|docs", "description": "...", "files": ["..."], "depends_on": []}]}"""


def _task_prompt(p: Project, task: dict[str, Any], ws: Workspace, contracts: list[str]) -> str:
    plan = p.plan or {}
    others = [
        f"- {t['id']} [{t.get('status')}] {t.get('title', t['id'])}: owns {', '.join(t.get('files', [])) or '(unspecified)'}"
        for t in plan.get("tasks", []) if t["id"] != task["id"]
    ]
    return (
        f"## Product\n{json.dumps(p.brief.model_dump() if p.brief else {}, indent=1)[:3000]}\n\n"
        f"## Plan\n{plan.get('summary', '')}\nStack: {json.dumps(plan.get('stack', {}))}\n"
        f"Run: {json.dumps(plan.get('run', {}))}\n"
        f"Architecture: {json.dumps(plan.get('architecture', []))[:2500]}\n\n"
        f"## Other tasks (parallel agents)\n" + "\n".join(others) + "\n\n"
        + (f"## Interfaces published so far\n" + "\n".join(contracts)[-5000:] + "\n\n" if contracts else "")
        + f"## Workspace files\n{json.dumps(ws.tree()[:150])}\n\n"
        f"## YOUR TASK ({task['id']}): {task.get('title', task['id'])}\n{task.get('description', '')}\n"
        f"Files you own: {', '.join(task.get('files', [])) or 'choose sensible paths that no other task owns'}"
        + (f"\n\n## Previous attempt failed\n{task['feedback']}\nFix this: write every owned file in full." if task.get("feedback") else "")
    )


def missing_files(ws: Workspace, task: dict[str, Any]) -> list[str]:
    out = []
    for f in task.get("files", []):
        try:
            p = ws.resolve(f)
        except PermissionError:
            continue
        if not p.is_file() or p.stat().st_size == 0:
            out.append(f)
    return out


def _maybe_clone_base(orch: "Orchestrator", p: Project, ws: Workspace) -> str | None:
    s = p.survey or {}
    base = s.get("base") or {}
    url = str(base.get("url") or "")
    rejected = {str(x.get("name", "")).lower() for x in s.get("security", []) if x.get("verdict") == "reject"}
    if not orch.settings.adapt_clone or s.get("strategy") != "adapt" or not url.startswith("https://github.com/") or ws.tree():
        return None
    if any(r and r in url.lower() for r in rejected):
        return None
    dest = ws.root / "base"
    try:
        subprocess.run(["git", "clone", "--depth", "1", url, str(dest)], check=True, capture_output=True, timeout=180)
        subprocess.run(["rm", "-rf", str(dest / ".git")], check=False)
        return f"Cloned the base project {url} into base/ to adapt."
    except Exception as e:
        return f"Could not clone {url} ({e}); building from scratch."


def _set_task_status(orch: "Orchestrator", p: Project, tid: str, status: str) -> None:
    for t in (p.plan or {}).get("tasks", []):
        if t["id"] == tid:
            t["status"] = status
    orch.save(p, broadcast=False)
    orch.bus.publish(p.id, "plan", task=tid, status=status)


async def _absorb(orch: "Orchestrator", p: Project, user_msgs: list[str], needs: list[str], extra: int) -> int:
    if not user_msgs and not needs:
        return 0
    plan = p.plan or {}
    out = await orch.llm.complete_json(
        "orchestrator", ABSORB,
        f"## Plan tasks\n{json.dumps([{k: t.get(k) for k in ('id', 'title', 'files', 'status')} for t in plan.get('tasks', [])])}\n\n"
        f"## New user messages\n{json.dumps(user_msgs)}\n\n## Agent follow-up needs\n{json.dumps(needs)}",
    )
    if out.get("reply") and user_msgs:
        orch.say(p, out["reply"], kind="build-update")
    ids = {t["id"] for t in plan.get("tasks", [])}
    added = 0
    for t in out.get("tasks", [])[: max(0, MAX_EXTRA_TASKS - extra)]:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or f"x{len(ids) + 1}")
        while tid in ids:
            tid += "x"
        ids.add(tid)
        plan.setdefault("tasks", []).append({
            "id": tid, "title": t.get("title", tid), "area": t.get("area", "backend"),
            "description": t.get("description", ""), "files": [str(f) for f in t.get("files", [])],
            "depends_on": [d for d in t.get("depends_on", []) if d in ids], "status": "todo",
            "wave": max((x.get("wave", 0) for x in plan["tasks"]), default=0) + 1,
        })
        added += 1
    if added:
        orch.save(p)
        orch.bus.publish(p.id, "plan", added=added)
    return added


def unhandled_user_messages(p: Project) -> list[str]:
    out = []
    for m in p.messages:
        if m.role == "user" and not m.meta.get("handled"):
            m.meta["handled"] = True
            out.append(m.content)
    return out


async def run(orch: "Orchestrator", p: Project) -> None:
    ws = Workspace(orch.store.workspace(p.id))
    plan = p.plan or {}
    tasks: list[dict[str, Any]] = plan.get("tasks", [])
    for m in p.messages:  # everything said before the build is already in the brief/plan
        if m.role == "user":
            m.meta["handled"] = True
    if note := await asyncio.to_thread(_maybe_clone_base, orch, p, ws):
        orch.say(p, note)

    contracts: list[str] = []
    needs: list[str] = []
    carried: dict[str, tuple[AgentRun, asyncio.Task]] = {}  # task id -> waiting agent
    extra, round_no = 0, 0

    while True:
        extra += await _absorb(orch, p, unhandled_user_messages(p), needs, extra)
        needs = []
        status = {t["id"]: t.get("status", "todo") for t in tasks}
        ready = [t for t in tasks if status[t["id"]] == "todo" and all(status.get(d) in FINISHED for d in t.get("depends_on", []))]
        if not ready and not carried:
            if any(s == "todo" for s in status.values()):  # unreachable deps: release them
                ready = [t for t in tasks if status[t["id"]] == "todo"]
            else:
                break
        if not ready:
            orch.status(p, f"Waiting on your answer for {len(carried)} task(s); everything else is done.")
            await asyncio.wait([t for _, t in carried.values()], return_when=asyncio.FIRST_COMPLETED)
        else:
            round_no += 1
            # Ownership for this round: every file belongs to the task that lists it.
            ws.owners = {f: t["id"] for t in tasks for f in t.get("files", []) if status.get(t["id"]) != "done"}
            specs = [
                AgentSpec(name=f"dev:{t['id']}:{str(t.get('title', ''))[:28]}", role="coder", system=CODER,
                          task=_task_prompt(p, t, ws, contracts), tools=ws.tools(t["id"]), max_steps=14,
                          result_hint='{"summary": "...", "files": [...], "interfaces": "...", "needs": [...]}')
                for t in ready
            ]
            orch.status(p, f"Build round {round_no}: {len(specs)} coding agents in parallel"
                        + (f" ({len(carried)} waiting on you)" if carried else "") + "...")
            for t in ready:
                _set_task_status(orch, p, t["id"], "running")
            pairs = launch(orch, p, Stage.DEVELOP, round_no, specs)
            for t, pair in zip(ready, pairs):
                carried[t["id"]] = pair
            # Round ends when every agent is finished or parked on a user question.
            while any(r.status not in ("done", "failed", "waiting") for r, _ in carried.values()):
                await asyncio.sleep(1)

        for tid, (run_, task_) in list(carried.items()):
            if run_.status == "waiting":
                _set_task_status(orch, p, tid, "waiting")
                continue
            if not task_.done():
                continue
            result = task_.result()
            carried.pop(tid)
            task = next(t for t in tasks if t["id"] == tid)
            # Trust the files on disk, not the agent's summary.
            missing = missing_files(ws, task)
            problem = ("agent failed: " + str(result.get("error"))) if run_.status == "failed" else \
                      ("agent ran out of steps" if result.get("incomplete") and missing else "") or \
                      (f"these owned files were not written: {', '.join(missing)}" if missing else "")
            if problem:
                task["attempts"] = task.get("attempts", 1) + 1
                if task["attempts"] <= 2:
                    task["feedback"] = problem
                    _set_task_status(orch, p, tid, "todo")  # retried in the next round
                else:
                    _set_task_status(orch, p, tid, "failed")
                continue
            _set_task_status(orch, p, tid, "done")
            if result.get("interfaces"):
                contracts.append(f"[{tid}] {result['interfaces']}"[:1200])
            needs += [f"[{tid}] {n}" for n in result.get("needs", []) if isinstance(n, str) and n.strip()]
        orch.save(p)

    # Integration: deterministic checks decide; the integrator agent only fixes what they report.
    ws.owners = {}
    checks: list[dict[str, Any]] = []
    fixes: list[str] = []
    for it in range(1, orch.settings.integrate_iterations + 1):
        orch.status(p, f"Verifying the build (pass {it}): install, compile, build, smoke test...")
        checks = await verify(ws)
        failed = [c for c in checks if not c["ok"]]
        orch.bus.publish(p.id, "plan", checks=checks)
        if not failed or it == orch.settings.integrate_iterations:
            break
        orch.status(p, f"Integrator agent fixing {len(failed)} failing check(s)...")
        spec = AgentSpec(
            name=f"integrator:{it}", role="coder", system=INTEGRATOR,
            task=f"## Plan\n{json.dumps({k: plan.get(k) for k in ('summary', 'stack', 'run')})}\n\n"
                 f"## Failing checks\n" + "\n\n".join(f"### {c['name']}\n$ {c['cmd']}\n{c['output'][-2500:]}" for c in failed)
                 + f"\n\n## Interfaces\n" + "\n".join(contracts)[-4000:] + f"\n\n## Files\n{json.dumps(ws.tree())}",
            tools=ws.tools("integrator"), max_steps=16,
            result_hint='{"summary": "...", "fixed": [...]}')
        [res] = await run_round(orch, p, Stage.DEVELOP, round_no + it, [spec])
        fixes += [str(x) for x in res.get("fixed", [])]
    ok = all(c["ok"] for c in checks)
    result = {"status": "working" if ok else ("partial" if any(c["ok"] for c in checks) else "broken"),
              "checks": checks, "fixed": fixes,
              "remaining": [f"{c['name']}: {c['output'][-300:]}" for c in checks if not c["ok"]],
              "summary": ", ".join(f"{c['name']} {'✓' if c['ok'] else '✗'}" for c in checks)}
    plan["integration"] = result
    orch.save(p)
    done = sum(1 for t in tasks if t.get("status") == "done")
    orch.say(
        p,
        f"**Build finished**: {done}/{len(tasks)} tasks done in {round_no} rounds. "
        f"Verification: **{result['status']}** ({result['summary']})."
        + ("\n\nStill failing:\n" + "\n".join(f"- {r[:200]}" for r in result["remaining"]) if result["remaining"] else ""),
        kind="build",
    )


async def verify(ws: Workspace) -> list[dict[str, Any]]:
    """Facts, not claims: install deps, compile, build the UI, boot the server and hit it."""
    root, checks = ws.root, []

    async def check(name: str, cmd: str, timeout: float) -> bool:
        out = await ws.run(cmd, timeout=timeout)
        ok = out.startswith("exit 0")
        checks.append({"name": name, "cmd": cmd, "ok": ok, "output": out[-4000:]})
        return ok

    if (root / "requirements.txt").exists():
        await check("python deps", "uv venv -q --allow-existing .venv && uv pip install -q --python .venv/bin/python -r requirements.txt", 900)
    if (root / "app").is_dir():
        await check("python compile", "python3 -m compileall -q app", 120)
        py = ".venv/bin/python" if (root / ".venv").exists() else "python3"
        if await check("backend import", f"{py} -c 'import app.main as m; assert hasattr(m, \"app\")'", 120):
            port = free_port(8790)
            py = ".venv/bin/python" if (root / ".venv").exists() else "python3"
            await check("smoke test", f"{py} -m uvicorn app.main:app --port {port} >.smoke.log 2>&1 & PID=$!; "
                        f"for i in $(seq 1 25); do curl -s -o /dev/null http://127.0.0.1:{port}/ && break; sleep 1; done; "
                        f"code=$(curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{port}/); "
                        f"api=$(curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{port}/docs); "
                        "kill $PID 2>/dev/null; echo \"GET / -> $code, GET /docs -> $api\"; tail -20 .smoke.log; rm -f .smoke.log; "
                        "[ \"$code\" != 000 ] && [ \"$code\" -lt 500 ]", 90)
    else:
        checks.append({"name": "backend present", "cmd": "test -f app/main.py", "ok": False, "output": "app/main.py is missing"})
    if (root / "frontend" / "package.json").exists():
        await check("frontend build", "cd frontend && npm install --no-audit --no-fund --loglevel=error && npm run build", 900)
    return checks
