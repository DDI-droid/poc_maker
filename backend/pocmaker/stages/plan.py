"""Plan: the plan agent turns the brief + survey into an architecture and a dependency graph of build tasks.

Planning may ask the user (blocking: planning waits). The task graph is validated (unknown deps dropped, cycles
broken) and grouped into waves; the develop stage runs each wave as a round of parallel coding agents.
A manim animation of the plan is rendered in the background when manim is installed.
"""

from __future__ import annotations

import asyncio
import json
import time
import re
from typing import TYPE_CHECKING, Any

from .. import acceptance, dpa_reuse, pocllm, secrets
from ..agents import AgentSpec, run_round
from .develop import files_index
from ..domain import Project, Stage

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

PLANNER = """You are the plan agent of PoC Studio. Turn the brief and the survey of works into a build plan that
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
  The container runs `uvicorn app.main:app --host 0.0.0.0 --port 8000` (PoC Studio supplies the Dockerfile).
- Keys and AI inside the POC: the POC never ships with or borrows anyone's key. Every key/token it needs is read from
  an environment variable at runtime and listed in "secrets" (the user is asked for their own key). For model calls use
  the OpenAI chat-completions API with env LLM_API_KEY (secret), LLM_BASE_URL (default https://api.openai.com/v1) and
  LLM_MODEL (default gpt-6-luna); send "max_completion_tokens" (never "max_tokens") and no "temperature" (reasoning
  models reject both). The user picks the provider later (DPA's Sutradhar, OpenAI or another OpenAI-compatible
  endpoint), so never hardcode a provider, URL or model. Without the key the app must still run: the AI feature shows
  a clear "add your model key to enable this" state instead of failing. Don't use AI where the brief rules out cloud
  APIs.
- 5-10 tasks. Each task is one coding agent's job: a coherent set of 1-4 files it fully owns, listed in "files".
  No two tasks write the same file. Keep dependencies minimal so many tasks run in parallel.
- The UI must look polished and be obvious at first glance; it is judged from screenshots by a strict designer.
  Design it in "ui" first: the screens/views, the navigation between them, what is on the first screen (core content
  and the primary action, never a marketing hero), the layout (header + centered container, grids/columns) and the
  visual direction (palette, density, typography). Preload realistic sample data so nothing is empty.
- Nothing may be empty on first open, even before anyone adds a key. When the data comes from sources that need keys
  or accounts, still make the main screens useful without them: use a free source that needs no key where one exists
  (e.g. OpenStreetMap/Nominatim/Overpass for places and maps), and, unless the brief forbids sample data, a clearly
  labelled sample dataset that is used only until a real source is connected (with a visible "sample data" badge).
- Frontend ownership (styles must match components): one app-shell task owns frontend/package.json, index.html, tsconfig.json, vite.config.ts,
  src/main.tsx, src/App.tsx, src/App.css and src/theme.css (CSS variables + base styles for body, headings, buttons,
  inputs, cards) and the overall layout/navigation. Every other frontend task owns whole components as pairs
  src/components/Foo.tsx + src/components/Foo.css and styles every class it uses in its own CSS file. No separate
  "styles" task; no task owns a stylesheet for components it doesn't write. At most 3 frontend tasks.
- Contracts (binding for every coding agent; they work in parallel and only see these): every data entity that
  crosses a module or the API with its EXACT field names and types, every API route the frontend calls (method,
  path, request, response shape, errors), the functions one backend module provides to another (file + signature),
  and which route each primary UI action calls. One name per concept everywhere (never gstin in one place and
  vendor_gstin in another). Task descriptions refer to these names.
- "acceptance": concrete, checkable statements of what a user can do and see, with expected values where the brief
  or the user's files give them (e.g. "uploading sample_invoice.pdf shows vendor Acme and total 1,180.00"). A tester
  turns them into automated tests.
- If something essential is genuinely ambiguous, use ask_user with blocking=true (planning waits). Ask at most 2.

finish result shape:
{"summary": "<2-3 sentences>", "stack": {"frontend": "...", "backend": "...", "data": "...", "ai": "..."},
 "architecture": [{"name": "...", "kind": "frontend|backend|data|ai|infra", "description": "..."}],
 "ui": {"screens": [{"name": "...", "purpose": "...", "content": "..."}], "navigation": "...",
        "first_screen": "<what the user sees and can do immediately>", "layout": "...", "visual_style": "..."},
 "tasks": [{"id": "t1", "title": "...", "area": "frontend|backend|data|ai|infra|docs",
            "description": "<precise spec: behaviour, API routes, components, data shapes>",
            "files": ["relative/path", "..."], "depends_on": ["t0"]}],
 "contracts": {"entities": [{"name": "Invoice", "fields": {"id": "str", "vendor_gstin": "str", "grand_total": "float"}}],
               "api": [{"method": "POST", "path": "/api/...", "request": {...} | null, "response": {...}, "errors": "..."}],
               "modules": [{"file": "app/services.py", "exports": ["def extract(path: str) -> Invoice"]}],
               "ui_actions": [{"screen": "...", "action": "<button/form>", "calls": "POST /api/...", "then": "..."}]},
 "secrets": [{"name": "LLM_API_KEY", "service": "OpenAI", "purpose": "<what the key powers>"}],  // [] if none
 "run": {"port": 8000},
 "acceptance": ["<what a user can do and see, with expected values>"]}"""


def _ids(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", s)[:20] or "t"


FRONTEND_SETUP = ("frontend/package.json", "frontend/index.html", "frontend/tsconfig.json", "frontend/vite.config.ts",
                  "frontend/src/main.tsx")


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
        t["files"] = [str(f) for f in (t.get("files") or []) if not str(f).startswith(dpa_reuse.VENDOR_DIR)]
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
    # requirements.txt must belong to someone (box1 live test: no task owned it, so no dependency was ever declared):
    # the task that owns app/main.py, else the first backend task.
    if tasks and not any("requirements.txt" in t.get("files", []) for t in tasks):
        owner = next((t for t in tasks if "app/main.py" in t.get("files", [])), None) or \
            next((t for t in tasks if any(str(f).startswith("app/") for f in t.get("files", []))), None)
        if owner is not None:
            owner["files"] = [*owner.get("files", []), "requirements.txt"]
    # The frontend's setup files belong to the app-shell task (box1 runs: agents had to add follow-up tasks such as
    # "frontend TypeScript and Vite configuration" and "add pinned Leaflet dependencies" when nobody owned them).
    frontend = [t for t in tasks if any(str(f).startswith("frontend/") for f in t.get("files", []))]
    if frontend:
        shell = next((t for t in frontend if "frontend/src/App.tsx" in t["files"]), frontend[0])
        owned = {f for t in tasks for f in t.get("files", [])}
        shell["files"] = [*shell["files"], *(g for g in FRONTEND_SETUP if g not in owned)]
    # AI features need the model choice + key flow even when the planner forgets to list the key (box1 live test:
    # stack.ai described a chat-model call, an "Explain flags AI proxy" task existed, but "secrets" was missing).
    if not isinstance(plan.get("secrets"), list):
        plan["secrets"] = []
    if uses_ai(plan) and not pocllm.needs_llm(plan["secrets"]):
        plan["secrets"].append({"name": pocllm.LLM_KEY, "service": "AI model",
                                "purpose": str((plan.get("stack") or {}).get("ai") or "the POC's AI features")[:120]})
    return plan


NO_AI = re.compile(r"^\s*(?:(?:none|no|nothing|n/?a|not\s+[a-z]+|-)(?![a-z])|$)", re.I)


def uses_ai(plan: dict[str, Any]) -> bool:
    """Does the POC call a model? stack.ai describes one, or a task/contract mentions the model settings."""
    stack = plan.get("stack")
    ai = str((stack if isinstance(stack, dict) else {}).get("ai") or "")
    if ai and not NO_AI.match(ai):
        return True
    text = json.dumps([plan.get("tasks"), plan.get("contracts")], default=str)
    return any(k in text for k in (pocllm.LLM_KEY, "LLM_BASE_URL", "LLM_MODEL"))


def dpa_files(p: Project) -> list[dict[str, str]]:
    """The DPA files this build gets in vendor/dpa (recorded by the survey; older surveys: worked out again)."""
    survey = p.survey or {}
    if "dpa_files" in survey:
        return list(survey.get("dpa_files") or [])
    return dpa_reuse.pick_files(survey, p.runs)


def plan_task(orch: "Orchestrator", p: Project, files: list[dict[str, str]]) -> str:
    return (
        f"## Brief\n{json.dumps(p.brief.model_dump() if p.brief else {}, indent=1)}\n\n"
        f"## Survey of works\n{json.dumps({k: v for k, v in (p.survey or {}).items() if k not in ('findings', 'dpa_files')}, indent=1)[:9000]}\n\n"
        + dpa_reuse.plan_note(files)
        + f"## Conversation\n{orch.transcript(p, limit=12)}\n\n"
        + (f"## User's files (copied into the workspace before the build)\n{idx}\n\n" if (idx := files_index(p)) else "")
        + "Produce the plan and call finish."
    )


async def run(orch: "Orchestrator", p: Project) -> None:
    orch.status(p, "Plan agent is designing the build...")
    reuse = dpa_files(p)
    task = plan_task(orch, p, reuse)
    spec = AgentSpec(name="planner", role="planner", system=PLANNER, task=task, tools=[], max_steps=4,
                     result_hint='{"summary": "...", "stack": {...}, "architecture": [...], "ui": {...}, "tasks": [...], "contracts": {...}, "secrets": [...], "run": {...}, "acceptance": [...]}')
    [result] = await run_round(orch, p, Stage.PLAN, 1, [spec])
    if not result.get("tasks"):
        # The agent loop can end without a usable plan on small models; ask once more, directly.
        result = await orch.llm.complete_json("planner", PLANNER, task, purpose="plan:fallback-json")
    plan = normalise(result)
    plan["animation"] = None
    plan["dpa_files"] = reuse  # copied into vendor/dpa when the build starts (develop)
    plan["made_at"] = time.time()  # messages after this are not in the plan: the build reads them
    p.plan = plan
    await acceptance.ensure_contracts(orch, p)  # wave 0: binding names and shapes before any coder starts
    orch.save(p)
    orch.bus.publish(p.id, "plan", plan=plan)
    orch.say(
        p,
        f"**Plan ready**: {len(plan['tasks'])} tasks in {plan['waves']} parallel waves.\n\n{plan['summary']}",
        kind="plan",
    )
    # AI features: ask in chat which model the POC should use (Sutradhar, OpenAI or another endpoint), then its key.
    needs = plan.get("secrets") or []
    if pocllm.needs_llm(needs):
        llm = next((n for n in needs if isinstance(n, dict) and str(n.get("name", "")).upper() == pocllm.LLM_KEY), {})
        pocllm.start(orch, p, purpose=str(llm.get("purpose") or "")[:120])
    # Other keys the POC needs: ask the user for their own (never PoC Studio's). Non-blocking: the build goes on.
    secrets.register(orch, p, needs, asked_by="planner")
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
