"""Plan: the plan agent turns the brief + survey into an architecture and a dependency graph of build tasks.

Planning may ask the user (blocking: planning waits). The task graph is validated (unknown deps dropped, cycles
broken) and grouped into waves; the develop stage runs each wave as a round of parallel coding agents.
A manim animation of the plan is rendered in the background when manim is installed.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any

from ..agents import AgentSpec, run_round
from ..domain import Project, Stage

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

PLANNER = """You are the plan agent of POC Maker. Turn the brief and the survey of works into a build plan that
coding agents can execute in parallel waves to produce a working, visually impressive POC in one sitting.

Rules:
- Stack: FastAPI (Python) backend + React (Vite, TypeScript) frontend served by the backend, SQLite/JSON files for
  data, realistic mock data where real data is unavailable. Use the survey's components and the base project as
  references and dependencies, but write the POC in THIS layout (all paths relative to the workspace root):
    app/main.py            FastAPI app object `app`; mounts frontend/dist at / ; API routes under /api
    app/<modules>.py       backend modules (routers, services, models, data)
    requirements.txt       pinned Python deps (fastapi, uvicorn, ...)
    frontend/package.json  Vite + React + TS; `npm run build` outputs frontend/dist
    frontend/index.html, frontend/src/...   the UI
    data/                  seed / mock data files
    README.md
  The container runs `uvicorn app.main:app --host 0.0.0.0 --port 8000` (POC Maker supplies the Dockerfile).
- Model calls inside the POC go to an OpenAI-compatible endpoint read from env (LLM_BASE_URL, LLM_MODEL, LLM_API_KEY).
- 5-10 tasks. Each task is one coding agent's job: a coherent set of 1-4 files it fully owns, listed in "files".
  No two tasks write the same file. Keep dependencies minimal so many tasks run in parallel.
- The UI must look polished: a consistent theme, real layout, empty/loading states, sample data preloaded.
- If something essential is genuinely ambiguous, use ask_user with blocking=true (planning waits). Ask at most 2.

finish result shape:
{"summary": "<2-3 sentences>", "stack": {"frontend": "...", "backend": "...", "data": "...", "ai": "..."},
 "architecture": [{"name": "...", "kind": "frontend|backend|data|ai|infra", "description": "..."}],
 "tasks": [{"id": "t1", "title": "...", "area": "frontend|backend|data|ai|infra|docs",
            "description": "<precise spec: behaviour, API routes, components, data shapes>",
            "files": ["relative/path", "..."], "depends_on": ["t0"]}],
 "run": {"port": 8000},
 "acceptance": ["<checks that prove the POC works>"]}"""


def _ids(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", s)[:20] or "t"


def normalise(plan: dict[str, Any]) -> dict[str, Any]:
    """Unique ids, known deps only, no cycles, waves = topological levels."""
    tasks = [t for t in plan.get("tasks", []) if isinstance(t, dict)]
    seen: set[str] = set()
    for i, t in enumerate(tasks):
        tid = _ids(str(t.get("id") or f"t{i + 1}"))
        while tid in seen:
            tid += "x"
        seen.add(tid)
        t["id"] = tid
        t.setdefault("title", tid)
        t.setdefault("description", "")
        t.setdefault("area", "backend")
        t["files"] = [str(f) for f in (t.get("files") or [])]
        t["status"] = "todo"
    ids = {t["id"] for t in tasks}
    for t in tasks:
        t["depends_on"] = [d for d in (t.get("depends_on") or []) if d in ids and d != t["id"]]
    # Kahn's algorithm; anything left in a cycle loses its remaining deps.
    level: dict[str, int] = {}
    remaining = {t["id"]: set(t["depends_on"]) for t in tasks}
    wave = 0
    while remaining:
        ready = [tid for tid, deps in remaining.items() if not deps]
        if not ready:  # cycle
            tid = min(remaining, key=lambda k: len(remaining[k]))
            next(t for t in tasks if t["id"] == tid)["depends_on"] = []
            remaining[tid] = set()
            continue
        for tid in ready:
            level[tid] = wave
            del remaining[tid]
        for deps in remaining.values():
            deps.difference_update(ready)
        wave += 1
    for t in tasks:
        t["wave"] = level.get(t["id"], 0)
    plan["tasks"] = tasks
    plan["waves"] = max(level.values(), default=-1) + 1
    plan.setdefault("summary", "")
    plan.setdefault("stack", {})
    plan.setdefault("architecture", [])
    plan.setdefault("run", {"port": 8000})
    plan.setdefault("acceptance", [])
    return plan


async def run(orch: "Orchestrator", p: Project) -> None:
    orch.status(p, "Plan agent is designing the build...")
    task = (
        f"## Brief\n{json.dumps(p.brief.model_dump() if p.brief else {}, indent=1)}\n\n"
        f"## Survey of works\n{json.dumps({k: v for k, v in (p.survey or {}).items() if k != 'findings'}, indent=1)[:9000]}\n\n"
        f"## Conversation\n{orch.transcript(p, limit=12)}\n\nProduce the plan and call finish."
    )
    spec = AgentSpec(name="planner", role="planner", system=PLANNER, task=task, tools=[], max_steps=4,
                     result_hint='{"summary": "...", "stack": {...}, "architecture": [...], "tasks": [...], "run": {...}, "acceptance": [...]}')
    [result] = await run_round(orch, p, Stage.PLAN, 1, [spec])
    if not result.get("tasks"):
        # The agent loop can end without a usable plan on small models; ask once more, directly.
        result = await orch.llm.complete_json("planner", PLANNER, task)
    plan = normalise(result)
    plan["animation"] = None
    p.plan = plan
    orch.save(p)
    orch.bus.publish(p.id, "plan", plan=plan)
    orch.say(
        p,
        f"**Plan ready**: {len(plan['tasks'])} tasks in {plan['waves']} parallel waves.\n\n{plan['summary']}",
        kind="plan",
    )
    asyncio.create_task(_animate(orch, p))


async def _animate(orch: "Orchestrator", p: Project) -> None:
    from ..planviz import render_plan_animation

    try:
        path = await render_plan_animation(orch.store.dir(p.id), p.plan or {}, p.name)
    except Exception as e:  # the animation is a bonus; never fail the pipeline over it
        orch.bus.publish(p.id, "plan", animation_error=str(e)[:300])
        return
    if path and p.plan is not None:
        p.plan["animation"] = path
        orch.save(p)
        orch.bus.publish(p.id, "plan", animation=path)
