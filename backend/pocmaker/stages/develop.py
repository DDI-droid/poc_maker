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

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

MAX_EXTRA_TASKS = 8
FINISHED = {"done", "failed"}

CODER = """You are a senior engineer on POC Maker's build team, one of several coding agents working in parallel
on the same workspace. Implement YOUR task completely: real, working code, no placeholders, no TODOs, no
"implement later". Use realistic sample data where real data is missing. Make the UI genuinely good-looking
(consistent theme, spacing, typography, empty and loading states).

Rules:
- Write only the files your task owns (listed below) plus new files no other task owns.
- Other tasks build the rest in parallel: follow the plan's file layout and the published interfaces exactly so
  everything fits together. Read existing files before depending on them.
- Prefer small, dependable dependencies; pin versions in requirements.txt / package.json.
- Check your work when possible (e.g. `python -m py_compile <file>`); don't start long-running servers.
- If you truly need a decision from the user, use ask_user (blocking only if you cannot proceed at all).
Finish with: {"summary": "...", "files": ["..."], "interfaces": "<routes, exports, env vars others rely on>",
"needs": ["<changes needed in files you don't own, if any>"]}"""

INTEGRATOR = """You are the integration engineer of POC Maker. All tasks are written. Make the POC actually run:
1. Inspect the workspace. Ensure dependency files are complete and consistent (requirements.txt, package.json).
2. Install and build: e.g. `pip install -r requirements.txt` in a venv, `npm install && npm run build` for a
   frontend (use timeouts of 300-600s for installs).
3. Smoke test: import/compile the backend; start it briefly in the background with a timeout and curl the main
   routes, e.g. `timeout 20 python -m uvicorn app.main:app --port 8765 & sleep 8; curl -s localhost:8765/...`.
4. Fix every error you find (you may edit any file). Make sure a Dockerfile exists that builds and runs the whole
   POC on the planned port, and a README explains it.
Finish with: {"summary": "...", "status": "working|partial|broken", "fixed": ["..."], "remaining": ["..."],
"port": <container port>}"""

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
    )


def _maybe_clone_base(orch: "Orchestrator", p: Project, ws: Workspace) -> str | None:
    s = p.survey or {}
    base = s.get("base") or {}
    url = str(base.get("url") or "")
    rejected = {str(x.get("name", "")).lower() for x in s.get("security", []) if x.get("verdict") == "reject"}
    if s.get("strategy") != "adapt" or not url.startswith("https://github.com/") or ws.tree():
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
            _set_task_status(orch, p, tid, "failed" if run_.status == "failed" else "done")
            if result.get("interfaces"):
                contracts.append(f"[{tid}] {result['interfaces']}"[:1200])
            needs += [f"[{tid}] {n}" for n in result.get("needs", []) if isinstance(n, str) and n.strip()]
        orch.save(p)

    # Integration: make it build and run.
    orch.status(p, "Integrator agent is installing, building and smoke-testing the POC...")
    ws.owners = {}
    spec = AgentSpec(name="integrator", role="coder", system=INTEGRATOR,
                     task=f"## Plan\n{json.dumps({k: plan.get(k) for k in ('summary', 'stack', 'run', 'acceptance')})}\n\n"
                          f"## Interfaces\n" + "\n".join(contracts)[-6000:] + f"\n\n## Files\n{json.dumps(ws.tree())}",
                     tools=ws.tools("integrator"), max_steps=24,
                     result_hint='{"summary": "...", "status": "working|partial|broken", "fixed": [...], "remaining": [...], "port": 8000}')
    [result] = await run_round(orch, p, Stage.DEVELOP, round_no + 1, [spec])
    plan["integration"] = result
    if result.get("port"):
        plan.setdefault("run", {})["port"] = result["port"]
    orch.save(p)
    done = sum(1 for t in tasks if t.get("status") == "done")
    orch.say(
        p,
        f"**Build finished**: {done}/{len(tasks)} tasks done in {round_no} rounds. "
        f"Integration: **{result.get('status', 'unknown')}**. {result.get('summary', '')}"
        + ("\n\nStill open: " + "; ".join(map(str, result.get("remaining", []))) if result.get("remaining") else ""),
        kind="build",
    )
