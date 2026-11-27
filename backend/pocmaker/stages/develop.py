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
import logging
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import acceptance, dpa_reuse, visual
from ..agents import AgentSpec, launch, run_round
from ..domain import AgentRun, Project, Stage
from .. import sandbox
from ..sandbox import clean_env
from ..workspace import Workspace
from .deploy import free_port

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

MAX_EXTRA_TASKS = 8
FINISHED = {"done", "failed", "cancelled"}

CODER = """You are a senior engineer on PoC Studio's build team, one of several coding agents working in parallel
on the same workspace. Implement YOUR task completely: real, working code, no placeholders, no TODOs, no
"implement later". Use realistic sample data where real data is missing.

UI rules (frontend tasks). The UI is judged from screenshots by a strict designer; an unstyled or cluttered page fails.
- It is a tool, not a landing page: the core content and the primary action are visible on the first screen. No hero
  banners, slogans or repeated taglines; one short title is enough. One disclaimer at most, in the footer.
- Real layout: a header/top bar with the app name and navigation (if there is more than one view), a centered
  container (max-width ~1200px, consistent side padding), grids/columns for collections, cards with clear headers.
- Styling contract: frontend/src/theme.css (owned by the app-shell task) defines CSS variables (colors, spacing scale,
  radius, fonts) and base styles for body, headings, links, buttons, inputs. Every component file Foo.tsx imports
  its own Foo.css and styles EVERY className it uses there, with the theme variables. Never use a class you do not
  style; a build check fails the build on unstyled classes.
- Buttons and inputs always have visible text/icons with strong contrast, hover/focus states and a clear selected
  state for toggles/tabs. Labels and values are separate elements with spacing (never "LabelValue" glued together).
- Hierarchy: the most important number/status is largest; metadata is smaller and muted. Group related things.
- Charts: distinct, correctly formatted axis ticks; the domain matches the data shown.
- Responsive: works at 390px wide (stacked layout, no horizontal scroll).

Project layout (fixed): app/main.py (FastAPI `app`, API under /api, serves frontend/dist at /), app/*.py modules,
requirements.txt, frontend/ (Vite + React + TS, `npm run build` -> frontend/dist), data/ (seed data), README.md.
Imports between backend modules use the `app.` package (e.g. `from app.services import x`); add app/__init__.py
if your task owns the package root.

Keys and AI:
- Never hardcode, invent or borrow keys. Read every key/token from an environment variable at runtime (backend only,
  never in frontend code); the user supplies their own. Model calls: OpenAI chat-completions with env LLM_API_KEY,
  LLM_BASE_URL (default https://api.openai.com/v1), LLM_MODEL (default gpt-6-luna); send "max_completion_tokens",
  never "max_tokens" or "temperature". The provider is the user's choice (DPA Sutradhar, OpenAI or another
  OpenAI-compatible endpoint): never hardcode a provider, URL or model. If the key is missing, the feature returns a
  clear JSON message and the UI shows "Add your model key to enable <feature>" while everything else keeps working.
- API errors are always JSON ({"detail": ...}); the UI reads error bodies safely and never assumes success.

Rules:
- The contracts (CONTRACTS.md, also below) are binding: use exactly their routes, entity field names, response
  shapes and function signatures, in both directions (what you provide and what you call). Acceptance tests are
  written from them. If a contract is wrong or missing something, follow it as far as possible and report it in needs.
- Work efficiently: read only the files you depend on, then write your files with write_file early. Writing your
  owned files is the job; an agent that only reads has failed.
- Write only the files your task owns (listed below) plus new files no other task owns.
- Other tasks build the rest in parallel: follow the plan's file layout and the published interfaces exactly so
  everything fits together. Read existing files before depending on them.
- Prefer small, dependable dependencies; pin versions in requirements.txt / package.json.
- Don't install packages or set up environments: commands run in a sandbox where the system and home directory are
  read-only, and after your round the build checks install requirements.txt into the workspace's .venv, install
  the frontend packages and run everything. Check syntax with `python -m py_compile <file>`; never spend steps on
  pip/npm installs or import checks of third-party packages. Don't start long-running servers.
- If you truly need a decision from the user, use ask_user (blocking only if you cannot proceed at all).
Finish with: {"summary": "...", "files": ["..."], "interfaces": "<routes, exports, env vars others rely on>",
"needs": ["<changes needed in files you don't own, if any>"]}"""

INTEGRATOR = """You are the integration engineer of PoC Studio. The build was verified and some checks failed; the
failing commands and their output are below. Find the root cause of each failure and fix it by editing files
(you may edit any file). Typical causes: missing dependency in requirements.txt or package.json, wrong import
path (backend modules import via `app.`), missing app/__init__.py, mismatched names between modules, TypeScript
errors. Re-run the failing command with the run tool to confirm your fix. Keep the fixed layout: app/main.py,
requirements.txt, frontend/ (build -> frontend/dist).
Never install packages yourself (no pip install, --target folders or PYTHONPATH tricks): the checks run in a clean
environment that installs only what requirements.txt and frontend/package.json declare. A ModuleNotFoundError means
the package is missing from requirements.txt: add it there.
For a "ui styles" failure: read the listed component files and add real, theme-consistent CSS rules for every
listed class in the CSS file that belongs to that component (create Foo.css next to Foo.tsx and import it if
missing), or remove classes that serve no purpose. Don't just add empty rules.
For "acceptance" failures: the tests under tests/acceptance/ encode the brief and the contracts (CONTRACTS.md); fix
the APP so they pass (mismatched field names between modules, wrong calculations, routes that 500, a UI action that
is missing or calls the wrong route). You cannot edit the tests or the contracts. If a test truly contradicts the
brief or the contracts, don't work around it: list it in "disputed" with the reason. Re-run checks only on commands
that don't change the workspace data (the acceptance tests run on a throwaway copy anyway).
Finish with: {"summary": "...", "fixed": ["..."], "disputed": [{"test": "<test or flow name>", "reason": "..."}]}"""

UI_FIXER = """You are the UI engineer of PoC Studio. The app builds and runs, but a strict product designer reviewed
screenshots of it (desktop and mobile) and found the problems below. Fix every critical and major issue, and the
minor ones where cheap, by editing the frontend (any file under frontend/src; frontend/index.html). Restructure the
layout where the review asks for it: don't just tweak colors. Keep all behaviour, API calls and data flow working.
Follow the UI rules: tool-first layout (core content and primary action on the first screen), header + centered
container, every className styled in the component's own CSS file using the theme variables, high-contrast buttons
with visible labels, clear hierarchy, no repeated marketing copy, responsive at 390px.
Work efficiently: read the frontend files, then rewrite the ones that need it with write_file. Finish by running
`cd frontend && npm run build` and fixing any error it reports.
Finish with: {"summary": "...", "fixed": ["<issue -> what you changed>"]}"""

ABSORB = """You are the orchestrator of PoC Studio during the build. The user sent new messages, and/or agents
reported follow-up needs. Turn them into new build tasks (or none if nothing needs changing). Each task is one
coding agent's job and must list the files it owns.
Never re-create a task that already exists in the plan: a task with status todo/running/waiting will still run and
already covers its files, so a need aimed at those files needs no new task. Only create a task for work that no
existing task covers, or a follow-up edit to files of a task that is already done. Most agent needs need no new task.
Every user change request that asks for something new needs a task (source "user"), even if it edits files of an
existing task; give it a title that says what changes (e.g. "Dashboard: switch the chart to bars").
Plan each change like the planner does, for a team of coding agents working in parallel: split a request that touches
independent parts (e.g. a backend route, the page that calls it, a new component) into separate tasks with disjoint
files so they run at the same time; use depends_on only for a real order. Messages may come from several people on
the POC (or their agents): treat each request on its own merits.
If a change adds or renames routes, fields or functions that more than one task uses, add them to "contracts" (same
shape as the current contracts: an entity's "fields" is an object {"field": "type"}) so the parallel agents agree on the exact names; existing contracts stay binding.
If a message retracts or postpones a requested change ("not now", "skip that", "don't do X"), put the ids of its
tasks in "cancel" (only tasks that are todo can be cancelled) and create no task for it. A message that asks for
nothing (a greeting, a test) needs no task.
JSON: {"reply": "<one short sentence to the user, or empty>", "cancel": ["<task id>"], "tasks": [{"id": "x1", "title": "...",
"source": "user|agent", "area": "frontend|backend|data|ai|infra|docs", "description": "...", "files": ["..."],
"depends_on": []}], "contracts": {"entities": [], "api": [], "modules": [], "ui_actions": []}}"""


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
        f"Architecture: {json.dumps(plan.get('architecture', []))[:2500]}\n"
        + (f"UI spec: {json.dumps(plan.get('ui'))[:2500]}\n" if plan.get("ui") else "") + "\n"
        + (f"## Contracts (binding; also in CONTRACTS.md)\n{md[:8000]}\n" if (md := acceptance.contracts_markdown(plan.get("contracts") or {})) else "")
        + f"## Other tasks (parallel agents)\n" + "\n".join(others) + "\n\n"
        + (f"## Interfaces published so far\n" + "\n".join(contracts)[-5000:] + "\n\n" if contracts else "")
        + (f"## User's files\n{idx}\n\n" if (idx := files_index(p, limit=40)) else "")
        + f"## Workspace files\n{json.dumps([f for f in ws.tree() if not f.startswith('data/uploads/')][:150])}\n\n"
        f"## YOUR TASK ({task['id']}): {task.get('title', task['id'])}\n{task.get('description', '')}\n"
        f"Files you own: {', '.join(task.get('files', [])) or 'choose sensible paths that no other task owns'}"
        + (f"\n\n## Previous attempt failed\n{task['feedback']}\nFix this: write every owned file in full." if task.get("feedback") else "")
    )


MAX_STAGED_BYTES = 300 * 1024 * 1024


def ws_path(att) -> str:
    """Where a shared file lives inside the POC workspace."""
    return "data/" + att.path


def ws_text_path(att) -> str | None:
    tp = att.meta.get("text_path")
    return "data/uploads/_text/" + tp.removeprefix("text/") if tp else None


def files_index(p: Project, limit: int = 80) -> str:
    """Compact list of the user's files for planner/coder prompts ('' when there are none).

    Files that could not be copied into the workspace (meta staged=False) are left out: agents must not be told to
    load a path that does not exist."""
    files = [a for a in p.attachments if a.kind != "archive" and a.meta.get("staged") is not False]
    if not files:
        return ""
    lines = []
    for a in files[:limit]:
        text = ws_text_path(a)
        gist = " ".join(a.digest.split())[:140]
        lines.append(f"- {ws_path(a)} ({a.kind}, {a.size:,} B)" + (f"; full text: {text}" if text else "") + f" | {gist}")
    more = f"\n... and {len(files) - limit} more (see data/uploads/INDEX.md)" if len(files) > limit else ""
    return ("The user's files are in the workspace (originals under data/uploads/, extracted text under "
            "data/uploads/_text/, index in data/uploads/INDEX.md). Use them as the POC's real content/data where they "
            "fit (load them from these paths at runtime; don't paste their content into code):\n" + "\n".join(lines) + more)


def stage_user_files(orch: "Orchestrator", p: Project, ws: Workspace) -> str | None:
    """Copy the user's files (and their extracted text) into the workspace's data/uploads/.

    Runs before every build, so files shared after the first build (e.g. with a live change request) reach the
    workspace too. Each attachment records meta["staged"] (True, or False when it could not be copied)."""
    import shutil

    files = [a for a in p.attachments if a.kind != "archive"]
    if not files:
        return None
    src_root = orch.store.dir(p.id)
    total = sum(a.size for a in files if a.meta.get("staged"))
    copied = skipped = 0
    copied_bytes = 0
    for a in files:
        dst = ws.root / ws_path(a)
        if a.meta.get("staged") and dst.is_file():
            continue
        src = src_root / a.path
        if not src.is_file() or total + a.size > MAX_STAGED_BYTES:
            if a.meta.get("staged") is not False:
                skipped += 1
            a.meta["staged"] = False
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        a.meta["staged"] = True
        total += a.size
        copied_bytes += a.size
        copied += 1
        if (tp := a.meta.get("text_path")) and (src_root / tp).is_file():
            tdst = ws.root / ws_text_path(a)
            tdst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_root / tp, tdst)
    index_file = ws.root / "data" / "uploads" / "INDEX.md"
    if not copied and not skipped and index_file.exists():
        return None
    staged = [a for a in files if a.meta.get("staged")]
    index = ["# User files", "", "| file | kind | bytes | extracted text | summary |", "|---|---|---|---|---|"]
    for a in staged:
        gist = " ".join(a.digest.split())[:200].replace("|", "/")
        index.append(f"| {ws_path(a)} | {a.kind} | {a.size} | {ws_text_path(a) or '-'} | {gist} |")
    if not_copied := [a for a in files if a.meta.get("staged") is False]:
        index += ["", "Not copied (size limit or missing): " + ", ".join(a.filename for a in not_copied)]
    index_file.parent.mkdir(parents=True, exist_ok=True)
    index_file.write_text("\n".join(index) + "\n", encoding="utf-8")
    if not copied and not skipped:
        return None
    return (f"Copied {copied} of your files ({copied_bytes / 1e6:.1f} MB) into the POC's data/uploads/ so it can use them"
            + (f"; {skipped} skipped (size limit)." if skipped else "."))


def coder_spec(p: Project, task: dict[str, Any], ws: Workspace, contracts: list[str]) -> AgentSpec:
    """The coding agent for one task. Its step budget grows with the files it owns, and from halfway through a
    checkpoint tells it which owned files are still missing (box1 live run: mimo spent 12 of 14 steps reading and
    trying to install packages, then ran out with 3 of 4 files unwritten, three attempts in a row)."""
    owned = [f for f in task.get("files", []) if isinstance(f, str)]
    max_steps = max(14, 8 + 3 * len(owned))

    def checkpoint(step: int, total: int) -> str | None:
        # From step 6 at the latest (box1 live test: a 10-file task with a 38-step budget looped on reads until its
        # context overflowed at step 17, before a halfway nudge at step 19).
        if step < min(total // 2, 6) or step >= total:
            return None
        missing = missing_files(ws, task)
        if not missing:
            return None
        return (f"Step {step} of {total}: these files you own are still not written: {', '.join(missing)}. "
                "Stop reading and running commands. Write them now with write_file, one complete file per step, "
                "then call finish.")

    return AgentSpec(name=f"dev:{task['id']}:{str(task.get('title', ''))[:28]}", role="coder", system=CODER,
                     task=_task_prompt(p, task, ws, contracts), tools=ws.tools(task["id"]), max_steps=max_steps,
                     result_hint='{"summary": "...", "files": [...], "interfaces": "...", "needs": [...]}',
                     checkpoint=checkpoint)


def attempt_feedback(problem: str, run: AgentRun, missing: list[str]) -> str:
    """What the next attempt is told: the problem, what the last attempt spent its steps on, and what to do first."""
    tools: dict[str, int] = {}
    for line in run.trail:
        name = line.split(" ", 2)[1] if " " in line else ""
        if name and name != "(nudged)":
            tools[name] = tools.get(name, 0) + 1
    used = ", ".join(f"{n} x{k}" for n, k in sorted(tools.items(), key=lambda kv: -kv[1])) or "nothing"
    out = f"{problem}. It used {run.steps} steps on: {used}."
    if missing:
        out += (f" Still missing: {', '.join(missing)} (files already written are kept). Write the missing files "
                "first, before reading anything else.")
    return out


def missing_files(ws: Workspace, task: dict[str, Any]) -> list[str]:
    """Owned paths not yet on disk. A directory entry ('data/invoices/') counts once it holds a non-empty file (box1
    live test: a task listing a folder could never finish, was nudged to 'write data/invoices/' for 10 steps, and
    failed although it had written its code)."""
    out = []
    for f in task.get("files", []):
        try:
            p = ws.resolve(f)
        except PermissionError:
            continue
        if str(f).endswith("/") or p.is_dir():
            if not (p.is_dir() and any(x.is_file() and x.stat().st_size > 0 for x in p.rglob("*"))):
                out.append(f)
        elif not p.is_file() or p.stat().st_size == 0:
            out.append(f)
    return out


def _maybe_clone_base(orch: "Orchestrator", p: Project, ws: Workspace) -> str | None:
    s = p.survey or {}
    base = s.get("base") or {}
    url = str(base.get("url") or "")
    rejected = {str(x.get("name", "")).lower() for x in s.get("security", []) if x.get("verdict") == "reject"}
    if not (orch.settings.adapt_clone and orch.settings.github_enabled) or s.get("strategy") != "adapt" or not url.startswith("https://github.com/") or ws.tree():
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
        f"## Current contracts (binding)\n{json.dumps(plan.get('contracts') or {})[:6000]}\n\n"
        f"## New user messages\n{json.dumps(user_msgs)}\n\n## Agent follow-up needs\n{json.dumps(needs)}",
        purpose="develop:absorb-changes",
    )
    if out.get("reply") and user_msgs:
        orch.say(p, out["reply"], kind="build-update")
    cancel_tasks(orch, p, out.get("cancel"))
    ids = {t["id"] for t in plan.get("tasks", [])}
    unfinished = [t for t in plan.get("tasks", []) if t.get("status") not in FINISHED]
    # Files still owned by unfinished tasks -> those tasks.
    pending_owner: dict[str, list[str]] = {}
    for t in unfinished:
        for f in t.get("files", []):
            pending_owner.setdefault(f, []).append(t["id"])
    titles = {str(t.get("title", "")).strip().lower() for t in unfinished}
    proposed = [t for t in out.get("tasks", []) if isinstance(t, dict)]
    room = max(0, MAX_EXTRA_TASKS - extra)
    added = dropped_user = 0
    for t in proposed:
        files = [str(f) for f in t.get("files", [])]
        source = str(t.get("source") or ("user" if user_msgs and not needs else "agent")).lower()
        overlap = sorted({o for f in files for o in pending_owner.get(f, [])})
        if source != "user" and (str(t.get("title", "")).strip().lower() in titles or overlap):
            # An agent need that an unfinished task already covers: re-creating it duplicated work (about a quarter
            # of develop spend) and caused file-ownership fights.
            log.info("absorb: skipped duplicate task %s (%s)", t.get("id"), t.get("title"))
            continue
        if added >= room:
            dropped_user += source == "user"
            continue
        tid = str(t.get("id") or f"x{len(ids) + 1}")
        while tid in ids:
            tid += "x"
        ids.add(tid)
        # A user's change to files an unfinished task still owns runs after that task instead of being dropped.
        deps = [d for d in t.get("depends_on", []) if d in ids and d != tid] + [o for o in overlap if o not in t.get("depends_on", [])]
        plan.setdefault("tasks", []).append({
            "id": tid, "title": t.get("title", tid), "area": t.get("area", "backend"), "source": source,
            "description": t.get("description", ""), "files": files, "depends_on": deps, "status": "todo",
            "wave": max((x.get("wave", 0) for x in plan["tasks"]), default=0) + 1,
        })
        added += 1
    if dropped_user:
        orch.say(p, f"This build already has its maximum of {MAX_EXTRA_TASKS} extra tasks, so {dropped_user} of your "
                    "changes did not make it in. Send them again once the build finishes.", kind="build-update")
    if added:
        merged = merge_contracts(plan, out.get("contracts"))
        new = plan["tasks"][-added:]
        if user_msgs:  # show the change plan: what gets built, and what runs in parallel
            first = [t for t in new if not any(d in {x["id"] for x in new} for d in t.get("depends_on", []))]
            lines = "\n".join(f"- {t['title']}" + (f" (after {', '.join(t['depends_on'])})" if t.get("depends_on") else "")
                              for t in new)
            orch.say(p, f"**Change plan**: {added} task{'s' if added > 1 else ''}, {len(first)} starting in parallel"
                        + (f"; {merged} contract update{'s' if merged > 1 else ''}" if merged else "") + f".\n{lines}",
                     kind="change-plan", tasks=[t["id"] for t in new])
        orch.save(p)
        orch.bus.publish(p.id, "plan", added=added)
    return added


def as_fields(raw: Any) -> dict[str, Any]:
    """Entity fields as {name: type}. Models sometimes send a list ([{"name": "due_date", "type": "date"}] or
    ["due_date"]) instead of the contract's object shape."""
    if isinstance(raw, dict):
        return dict(raw)
    out: dict[str, Any] = {}
    for f in raw if isinstance(raw, list) else []:
        if isinstance(f, dict) and f.get("name"):
            out[str(f["name"])] = f.get("type", "")
        elif isinstance(f, str) and f.strip():
            out[f.strip()] = ""
    return out


def cancel_tasks(orch: "Orchestrator", p: Project, ids: Any) -> None:
    """Cancel retracted tasks that haven't started; say plainly which ones are already being built."""
    tasks = {t["id"]: t for t in (p.plan or {}).get("tasks", [])}
    cancelled, running = [], []
    for tid in ids if isinstance(ids, list) else []:
        t = tasks.get(str(tid))
        if t is None:
            continue
        if t.get("status") == "todo":
            t["status"] = "cancelled"
            cancelled.append(t)
            orch.bus.publish(p.id, "plan", task=t["id"], status="cancelled")
        elif t.get("status") in ("running", "waiting"):
            running.append(t)
    if cancelled or running:
        orch.say(p, ("Cancelled: " + ", ".join(str(t.get("title")) for t in cancelled) + ". " if cancelled else "")
                 + ("Already being built, so it will finish: " + ", ".join(str(t.get("title")) for t in running)
                    + ". Ask me to undo it afterwards if you don't want it." if running else ""), kind="build-update")
        orch.save(p)


def merge_contracts(plan: dict[str, Any], extra: Any) -> int:
    """Add a change's new routes/fields/functions to the binding contracts (installed as CONTRACTS.md when the build
    rounds start). Existing entries are kept; an entity named again gains the new fields. Returns how many changed."""
    add = acceptance.normalise_contracts(extra)
    if not any(add.values()):
        return 0
    cur = acceptance.normalise_contracts(plan.get("contracts"))

    def key(kind: str, x: Any) -> str:
        if not isinstance(x, dict):
            return str(x)
        if kind == "api":
            return f"{str(x.get('method', '')).upper()} {x.get('path', '')}"
        return str(x.get("name") or x.get("action") or json.dumps(x, sort_keys=True))

    changed = 0
    for kind, items in add.items():
        index = {key(kind, x): x for x in cur[kind]}
        for x in items:
            k = key(kind, x)
            if k not in index:
                cur[kind].append(x)
                index[k] = x
                changed += 1
            elif kind == "entities" and isinstance(x, dict) and isinstance(index[k], dict):
                fields = as_fields(index[k].get("fields"))
                new_fields = {f: v for f, v in as_fields(x.get("fields")).items() if f not in fields}
                index[k]["fields"] = fields
                if new_fields:
                    fields.update(new_fields)
                    changed += 1
    plan["contracts"] = cur
    return changed


def round_owners(tasks: list[dict[str, Any]], status: dict[str, str], active: set[str]) -> dict[str, str]:
    """File -> owning task for a build round. Every file belongs to the unfinished task that lists it; a file listed
    by two (a follow-up queued behind the original) belongs to the one running now, then to the earlier one."""
    owners: dict[str, str] = {}
    for t in sorted((t for t in tasks if status.get(t["id"]) != "done"), key=lambda t: t["id"] not in active):
        for f in t.get("files", []):
            owners.setdefault(f, t["id"])
    return owners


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
    if not any(t.get("status") in FINISHED for t in tasks):
        made = plan.get("made_at") or float("inf")
        for m in p.messages:  # first build: everything said before the plan is already in the brief/plan
            if m.role == "user" and m.ts <= made:
                m.meta["handled"] = True
    if note := await asyncio.to_thread(_maybe_clone_base, orch, p, ws):
        orch.say(p, note)
    if note := await asyncio.to_thread(stage_user_files, orch, p, ws):
        orch.say(p, note)
    if note := await dpa_reuse.fetch(orch, p, ws):  # the survey's DPA picks, read-only under vendor/dpa
        orch.say(p, note)
    # Binding contracts for every agent (read-only for them); acceptance tests are written against them.
    acceptance.install_contracts(ws, plan)
    done_before = {t["id"] for t in tasks if t.get("status") == "done"}

    contracts: list[str] = []
    needs: list[str] = []
    carried: dict[str, tuple[AgentRun, asyncio.Task]] = {}  # task id -> waiting agent
    extra, round_no = 0, 0

    orch.absorbing.add(p.id)  # new requests join the next round (see Orchestrator.ack_text)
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
            ws.owners = round_owners(tasks, status, {t["id"] for t in ready} | set(carried))
            specs = [coder_spec(p, t, ws, contracts) for t in ready]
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
                    task["feedback"] = attempt_feedback(problem, run_, missing)
                    _set_task_status(orch, p, tid, "todo")  # retried in the next round
                else:
                    _set_task_status(orch, p, tid, "failed")
                continue
            _set_task_status(orch, p, tid, "done")
            if result.get("interfaces"):
                contracts.append(f"[{tid}] {result['interfaces']}"[:1200])
            needs += [f"[{tid}] {n}" for n in result.get("needs", []) if isinstance(n, str) and n.strip()]
        orch.save(p)

    orch.absorbing.discard(p.id)  # requests from now on become a change after this build
    ws.owners = {}
    # Whole files a failed task never wrote are a coding agent's job, not the integrator's: one more attempt now that
    # the rest of the app is on disk.
    round_no = await recover_failed_tasks(orch, p, ws, tasks, contracts, round_no)
    # Acceptance tests from the brief + contracts (not from the code), by an agent that wrote none of the app.
    changes = [f"{t.get('title', t['id'])}: {t.get('description', '')}"[:400] for t in tasks
               if t.get("source") == "user" and t["id"] not in done_before and t.get("status") == "done"]
    tests_pending = orch.settings.acceptance_tests
    if tests_pending and (ws.root / "app").is_dir():
        round_no = await acceptance.write_tests(orch, p, ws, round_no, changes=changes)
        tests_pending = False
    # Integration: deterministic checks decide; the integrator agent only fixes what they report.
    checks, fixes, round_no, disputes = await integrate(orch, p, ws, contracts, round_no, label="")
    if disputes and acceptance.acceptance_failed(checks):
        failing = "\n\n".join(c["output"][-1500:] for c in checks if c["name"].startswith("acceptance") and not c["ok"])
        round_no = await acceptance.write_tests(orch, p, ws, round_no, disputes=disputes, failing=failing)
        checks, more, round_no, _ = await integrate(orch, p, ws, contracts, round_no, label=" after test review",
                                                    iterations=2)
        fixes += more
    # Still broken: repair it ourselves before giving up (unfinished tasks again, then the integrator on what the
    # checks still report). A build that still fails after this is not deployed.
    cycles = orch.settings.repair_cycles
    used, stuck, last_sig = 0, 0, None
    for cycle in range(1, cycles + 1):
        if build_ok(checks):
            break
        used = cycle
        sig = failure_signature(checks)
        stuck = stuck + 1 if sig == last_sig else 0
        last_sig = sig
        failing_names = ", ".join(c["name"] for c in checks if acceptance.is_build_check(c) and not c["ok"])
        if cycle == 1:
            orch.say(p, f"The build still fails ({failing_names}). Repairing it myself (up to {cycles} passes).",
                     kind="build-update")
        round_no = await recover_failed_tasks(orch, p, ws, tasks, contracts, round_no)
        if tests_pending and (ws.root / "app").is_dir():
            round_no = await acceptance.write_tests(orch, p, ws, round_no, changes=changes)
            tests_pending = False
        # Same failure as the last pass: more steps, and told not to repeat what didn't work.
        note = (f"The last {stuck + 1} repair passes ended with exactly these failures. Don't repeat the same fix: "
                "read the exact error and the code around it, then take a different approach.") if stuck else ""
        checks, more, round_no, _ = await integrate(orch, p, ws, contracts, round_no, label=f" (repair {cycle})",
                                                    iterations=2, note=note, max_steps=40 if stuck else None)
        fixes += more
    checks, more, round_no = await fix_acceptance(orch, p, ws, contracts, checks, round_no)
    fixes += more
    # Design review: screenshots of the running app judged by the vision model; a UI agent fixes what it reports.
    # A working build is kept aside first: design fixes that break it (and can't be repaired) are rolled back.
    working = ws.snapshot(orch.store.dir(p.id) / "snapshots" / "working") if build_ok(checks) else None
    ui, round_no = await ui_review(orch, p, ws, contracts, checks, round_no)
    if ui.get("rechecked"):
        checks = ui.pop("rechecked")
    if working and not build_ok(checks):
        orch.status(p, "The design fixes broke the build: going back to the last working version...")
        ws.restore(working)
        checks = await verify(ws, orch.store.dir(p.id))
        ui["rolled_back"] = True
        ui["skipped"] = "the design fixes broke the build, so they were rolled back to the last working version"
    ok = all(c["ok"] for c in checks)
    result = {"status": "working" if ok else ("partial" if any(c["ok"] for c in checks) else "broken"),
              "build_ok": build_ok(checks), "checks": checks, "fixed": fixes,
              "remaining": [f"{c['name']}: {c['output'][-300:]}" for c in checks if not c["ok"]],
              "summary": ", ".join(f"{c['name']} {'✓' if c['ok'] else '✗'}" for c in checks),
              "ui_review": ui, "disputed_tests": disputes}
    plan["integration"] = result
    orch.save(p)
    done = sum(1 for t in tasks if t.get("status") == "done")
    ui_line = ""
    if ui.get("rounds"):
        last = ui["rounds"][-1]
        ui_line = (f"\n\nDesign review: **{last['score']:.0f}/10** ({last['verdict']}) after {len(ui['rounds'])} "
                   f"review{'s' if len(ui['rounds']) > 1 else ''}"
                   + ("; scores " + " -> ".join(f"{r['score']:.0f}" for r in ui["rounds"]) if len(ui["rounds"]) > 1 else "")
                   + f". {last.get('first_impression', '')}")
    elif ui.get("skipped"):
        ui_line = f"\n\nDesign review skipped: {ui['skipped']}"
    if ui.get("rolled_back") and ui.get("rounds"):
        ui_line += "\n\nThe design fixes broke the build, so I rolled them back to the last working version."
    head = (f"**Build finished**: {done}/{len(tasks)} tasks done in {round_no} rounds. "
            if result["build_ok"] else
            f"**The build still fails** after {used} repair pass{'es' if used != 1 else ''}, so I have not deployed "
            f"it ({done}/{len(tasks)} tasks done in {round_no} rounds). Send a message to make me try again. ")
    orch.say(
        p,
        head + f"Verification: **{result['status']}** ({result['summary']})."
        + ("\n\nStill failing:\n" + "\n".join(f"- {r[:200]}" for r in result["remaining"]) if result["remaining"] else "")
        + ui_line,
        kind="build",
    )


ACCEPTANCE_NOTE = ("The build works (install, compile, import, smoke test and frontend build all pass); only acceptance "
                   "tests fail. Fix the app so they pass (never the tests). Keep the build working: every change must "
                   "still import and build.")


async def fix_acceptance(orch: "Orchestrator", p: Project, ws: Workspace, contracts: list[str],
                         checks: list[dict[str, Any]], round_no: int) -> tuple[list[dict[str, Any]], list[str], int]:
    """box1 CuisineScope: the build passed but a real bug (saving then reloading an analysis crashed) went live because
    repairs only target build checks. A few passes on the failing acceptance tests; a pass that breaks the build is
    undone (the earlier run broke the build exactly this way)."""
    fixes: list[str] = []
    passes = orch.settings.acceptance_fix_passes
    if passes <= 0 or not build_ok(checks) or not acceptance.acceptance_failed(checks):
        return checks, fixes, round_no
    safe = ws.snapshot(orch.store.dir(p.id) / "snapshots" / "acceptance")
    for n in range(1, passes + 1):
        orch.status(p, f"The build works; fixing the failing acceptance tests (pass {n} of {passes})...")
        new, more, round_no, _ = await integrate(orch, p, ws, contracts, round_no, label=f" (acceptance {n})",
                                                 iterations=2, note=ACCEPTANCE_NOTE)
        if not build_ok(new):
            ws.restore(safe)
            checks = await verify(ws, orch.store.dir(p.id))
            orch.status(p, "An acceptance fix broke the build, so I undid it.")
            break
        checks, fixes = new, fixes + more
        if not acceptance.acceptance_failed(checks):
            break
        safe = ws.snapshot(orch.store.dir(p.id) / "snapshots" / "acceptance")
    return checks, fixes, round_no


def failure_signature(checks: list[dict[str, Any]]) -> tuple:
    """What is failing, and how (the end of each failing build check's output): equal means no progress."""
    return tuple(sorted((c["name"], c["output"][-400:]) for c in checks if acceptance.is_build_check(c) and not c["ok"]))


def build_ok(checks: list[dict[str, Any]]) -> bool:
    """The app installs, compiles, imports, boots and builds (acceptance tests are reported, not required)."""
    build = [c for c in checks if acceptance.is_build_check(c)]
    return bool(build) and all(c["ok"] for c in build)


def deployable(p: Project) -> bool:
    """False only when the last build's checks failed (older projects without the flag still deploy)."""
    return ((p.plan or {}).get("integration") or {}).get("build_ok", True) is not False


async def recover_failed_tasks(orch: "Orchestrator", p: Project, ws: Workspace, tasks: list[dict[str, Any]],
                               contracts: list[str], round_no: int) -> int:
    """One more coding attempt for tasks that failed with owned files still missing, now that the rest of the app is
    on disk (box1 live run: 4 of 7 tasks failed, so the backend had no app/main.py and the integrator, which fixes
    failing checks in 16-20 steps, could not write whole modules). Returns the last round number."""
    failed = [t for t in tasks if t.get("status") == "failed" and missing_files(ws, t)]
    if not failed:
        return round_no
    round_no += 1
    for t in failed:
        t["feedback"] = (f"Recovery attempt: earlier attempts ran out of steps before writing "
                         f"{', '.join(missing_files(ws, t))}. The rest of the app now exists on disk and the build is "
                         "broken until these files exist. Write the missing files first, one complete file per step.")
        _set_task_status(orch, p, t["id"], "running")
    ws.owners = round_owners(tasks, {t["id"]: t.get("status", "todo") for t in tasks}, {t["id"] for t in failed})
    orch.status(p, f"Recovery round: {len(failed)} unfinished task(s) get another coding agent...")
    try:
        await run_round(orch, p, Stage.DEVELOP, round_no, [coder_spec(p, t, ws, contracts) for t in failed])
    finally:
        ws.owners = {}
    for t in failed:
        _set_task_status(orch, p, t["id"], "failed" if missing_files(ws, t) else "done")
    return round_no


# box1 runs: repair agents spent 17-26 calls reading before their first edit and ran out at 16-20 steps.
FIXER_STEPS = 30


def steps_left(step: int, total: int) -> str | None:
    """A warning for fixers that read too long before changing anything."""
    left = total - step
    if left in (8, 3):
        return (f"Step {step} of {total}: {left} steps left. Stop reading. Make your fix now with edit_file or "
                "write_file, re-run the failing check once, then finish.")
    return None


async def integrate(orch: "Orchestrator", p: Project, ws: Workspace, contracts: list[str], round_no: int,
                    label: str, iterations: int | None = None, note: str = "", max_steps: int | None = None
                    ) -> tuple[list[dict[str, Any]], list[str], int, list[dict[str, Any]]]:
    """Verify; while checks fail, an integrator agent fixes them.

    Returns (checks, fixes, last round number, tests the integrator disputes)."""
    plan = p.plan or {}
    checks: list[dict[str, Any]] = []
    fixes: list[str] = []
    disputes: list[dict[str, Any]] = []
    iterations = iterations or orch.settings.integrate_iterations
    acceptance.protect(ws)
    for it in range(1, iterations + 1):
        orch.status(p, f"Verifying the build{label} (pass {it}): install, compile, build, smoke test, styles, "
                       "acceptance tests...")
        checks = await verify(ws, orch.store.dir(p.id))
        failed = [c for c in checks if not c["ok"]]
        orch.bus.publish(p.id, "plan", checks=checks)
        if not failed or it == iterations:
            break
        orch.status(p, f"Integrator agent fixing {len(failed)} failing check(s)...")
        round_no += 1
        md = acceptance.contracts_markdown(plan.get("contracts") or {})
        spec = AgentSpec(
            name=f"integrator{label.strip().replace(' ', '-')}:{it}", role="coder", system=INTEGRATOR,
            task=f"## Plan\n{json.dumps({k: plan.get(k) for k in ('summary', 'stack', 'run', 'ui')})[:4000]}\n\n"
                 + (f"## Contracts (binding)\n{md[:6000]}\n" if md else "")
                 + (f"## Earlier attempts\n{note}\n\n" if note else "")
                 + f"## Failing checks\n" + "\n\n".join(f"### {c['name']}\n$ {c['cmd']}\n{c['output'][-3000:]}" for c in failed)
                 + f"\n\n## Interfaces\n" + "\n".join(contracts)[-4000:] + f"\n\n## Files\n{json.dumps(ws.tree())}",
            tools=ws.tools("integrator"), max_steps=max_steps or FIXER_STEPS, checkpoint=steps_left,
            result_hint='{"summary": "...", "fixed": [...], "disputed": [{"test": "...", "reason": "..."}]}')
        [res] = await run_round(orch, p, Stage.DEVELOP, round_no, [spec])
        fixes += [str(x) for x in res.get("fixed", [])]
        disputes += [d for d in res.get("disputed", []) if isinstance(d, dict) and d.get("test")]
    return checks, fixes, round_no, disputes


async def ui_review(orch: "Orchestrator", p: Project, ws: Workspace, contracts: list[str],
                    checks: list[dict[str, Any]], round_no: int) -> tuple[dict[str, Any], int]:
    """Screenshot the running app, have the vision model review it, let a UI agent fix it; repeat while it fails."""
    out: dict[str, Any] = {"rounds": []}
    rounds = orch.settings.ui_review_rounds
    if rounds <= 0:
        return {"skipped": "turned off (ui_review_rounds = 0)"}, round_no
    if not (ws.root / "frontend" / "package.json").exists():
        return {"skipped": "no frontend"}, round_no
    if not all(c["ok"] for c in checks if acceptance.is_build_check(c)):
        return {"skipped": "the build checks are failing; fix those first"}, round_no
    if not orch.llm.supports_vision("vision"):
        return {"skipped": "no vision model configured"}, round_no
    shots_dir = orch.store.dir(p.id) / "review"
    for n in range(1, rounds + 2):  # review, fix, ..., final review
        orch.status(p, f"Design review {n}: taking screenshots of the running app...")
        try:
            async with serve(ws) as url:
                shots, console = await visual.screenshots(url, shots_dir, f"round{n}")
        except Exception as e:  # never fail the build over the review itself
            log.exception("screenshots failed")
            out["skipped"] = f"could not take screenshots ({type(e).__name__}: {str(e)[:200]})"
            break
        orch.status(p, f"Design review {n}: the vision model is reviewing the screenshots...")
        try:
            rev = await visual.review(orch.llm, p.brief.model_dump() if p.brief else {}, (p.plan or {}).get("ui"), shots, console)
        except Exception as e:
            log.exception("design review failed")
            out["skipped"] = f"review failed ({type(e).__name__}: {str(e)[:200]})"
            break
        rev["screenshots"] = [s.relative_to(orch.store.dir(p.id)).as_posix() for s in shots]
        out["rounds"].append(rev)
        orch.bus.publish(p.id, "plan", ui_review=rev)
        if rev["verdict"] == "pass" or n > rounds:
            break
        issues = "\n".join(f"- [{i.get('severity')}] {i.get('where')}: {i.get('problem')} -> fix: {i.get('fix')}"
                           for i in rev["issues"])
        orch.status(p, f"UI agent fixing {len(rev['issues'])} design issue(s) (score {rev['score']:.0f}/10)...")
        round_no += 1
        spec = AgentSpec(
            name=f"ui-fixer:{n}", role="coder", system=UI_FIXER,
            task=f"## Product\n{json.dumps(p.brief.model_dump() if p.brief else {})[:2500]}\n\n"
                 f"## UI spec\n{json.dumps((p.plan or {}).get('ui'))[:2500]}\n\n"
                 f"## Design review (score {rev['score']:.0f}/10)\nFirst impression: {rev.get('first_impression', '')}\n{issues}"
                 + (f"\n\n## Browser console errors\n" + "\n".join(console[:10]) if console else "")
                 + f"\n\n## Interfaces\n" + "\n".join(contracts)[-3000:] + f"\n\n## Files\n{json.dumps(ws.tree())}",
            tools=ws.tools("ui-fixer"), max_steps=FIXER_STEPS, checkpoint=steps_left,
            result_hint='{"summary": "...", "fixed": [...]}')
        [res] = await run_round(orch, p, Stage.DEVELOP, round_no, [spec])
        rev["fixed"] = [str(x) for x in res.get("fixed", [])]
        # The fix must not break the build: re-verify (and repair) before the next review.
        checks, _, round_no, _ = await integrate(orch, p, ws, contracts, round_no, label=" after UI fixes", iterations=2)
        out["rechecked"] = checks
        if not all(c["ok"] for c in checks if acceptance.is_build_check(c)):
            out["skipped"] = "the build broke after UI fixes and could not be repaired"
            break
    return out, round_no


class serve:
    """Run the built app (uvicorn app.main:app) on a free port for the duration of a block."""

    def __init__(self, ws: Workspace, python: Path | None = None) -> None:
        self.ws = ws
        self.python = python  # e.g. the real workspace's venv when serving a throwaway copy
        self.proc: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> str:
        root = self.ws.root
        venv = self.python or acceptance.venv_python(root)
        py = str(venv) if venv else "python3"
        port = free_port(8790)
        argv = sandbox.wrap([py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)], root,
                            ro=[Path(py).parent.parent] if self.python else None)
        self.proc = await asyncio.create_subprocess_exec(
            *argv, cwd=root, env=clean_env(), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
        url = f"http://127.0.0.1:{port}/"
        import httpx

        async with httpx.AsyncClient(timeout=2) as c:
            for _ in range(40):
                try:
                    if (await c.get(url)).status_code < 500:
                        return url
                except httpx.HTTPError:
                    pass
                if self.proc.returncode is not None:
                    break
                await asyncio.sleep(0.5)
        await self.__aexit__(None, None, None)
        raise RuntimeError("the app did not start")

    async def __aexit__(self, *exc: Any) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 10)
            except asyncio.TimeoutError:
                self.proc.kill()


# Import name -> PyPI package, where they differ or an extra is needed.
PYPI_NAMES = {"uvicorn": "uvicorn[standard]", "multipart": "python-multipart", "dotenv": "python-dotenv", "yaml": "pyyaml",
              "PIL": "pillow", "sklearn": "scikit-learn", "bs4": "beautifulsoup4", "dateutil": "python-dateutil",
              "jwt": "pyjwt", "docx": "python-docx", "pptx": "python-pptx", "fitz": "pymupdf", "cv2": "opencv-python-headless",
              "magic": "python-magic", "jose": "python-jose", "Crypto": "pycryptodome"}


def ensure_requirements(root: Path) -> str | None:
    """Write requirements.txt from the backend's imports when it is missing; returns what was written, else None.

    box1 live test: no task owned requirements.txt, so the build checks never installed anything and the backend
    import failed on `fastapi` through two repair passes (the integrator installed packages into a local folder
    instead, which the clean checks don't see). The layout requires the file, so PoC Studio guarantees it."""
    req = root / "requirements.txt"
    app = root / "app"
    if req.exists() or not app.is_dir():
        return None
    import ast

    local = {p.stem for p in app.rglob("*.py")} | {p.name for p in app.rglob("*") if p.is_dir()} | {"app"}
    mods: set[str] = set()
    uses_forms = False
    for f in app.rglob("*.py"):
        try:
            src = f.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except (OSError, SyntaxError):
            continue
        uses_forms = uses_forms or any(w in src for w in ("UploadFile", "File(", "Form("))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                mods.add(node.module.split(".")[0])
    third = sorted(m for m in mods if m not in sys.stdlib_module_names and m not in local)
    pkgs = list(dict.fromkeys(["fastapi", "uvicorn[standard]"] + [PYPI_NAMES.get(m, m) for m in third]
                              + (["python-multipart"] if uses_forms else [])))
    req.write_text("\n".join(pkgs) + "\n", encoding="utf-8")
    return ", ".join(pkgs)


async def verify(ws: Workspace, project_dir: Path | None = None) -> list[dict[str, Any]]:
    """Facts, not claims: install deps, compile, build the UI, boot the server and hit it; then, given the project
    dir (where the tester's tests are kept), run the acceptance tests on a throwaway copy."""
    root, checks = ws.root, []

    async def check(name: str, cmd: str, timeout: float) -> bool:
        out = await ws.run(cmd, timeout=timeout)
        ok = out.startswith("exit 0")
        checks.append({"name": name, "cmd": cmd, "ok": ok, "output": out[-4000:]})
        return ok

    if (generated := ensure_requirements(root)) is not None:
        checks.append({"name": "requirements.txt", "cmd": "(generated by PoC Studio)", "ok": True,
                       "output": f"requirements.txt was missing; generated from the backend's imports: {generated}"})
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
        if (styles := visual.unstyled_check(root / "frontend")) is not None:
            checks.append(styles)
    # Acceptance tests: only meaningful once the app imports (API) and builds and serves (UI flows). The tests are
    # restored from the tester's snapshot first, so whatever happened to tests/ meanwhile doesn't count.
    if project_dir is not None and acceptance.restore(ws, project_dir):
        passed = {c["name"] for c in checks if c["ok"]}
        if "backend import" in passed and (api := await acceptance.api_check(ws)) is not None:
            checks.append(api)
        if {"smoke test", "frontend build"} <= passed and (ui := await acceptance.ui_check(ws, project_dir / "review")) is not None:
            checks.append(ui)
    return checks
