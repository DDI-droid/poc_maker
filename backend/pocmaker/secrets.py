"""Keys for the generated POCs, supplied by the user per project.

Rules (owner's requirement): a POC never gets PoC Studio's own provider keys (e.g. the OPENAI_API_KEY in this repo's
.env). When a POC needs a key, PoC Studio asks the user to submit that POC's key now or later. Values:
- live only in data/secrets/<project_id>.json (mode 600), outside the project directory, so the project file
  endpoint can't serve them and they are never part of project.json, chat messages, question answers or prompts;
- are injected only into that project's running POC (container env / process env).

The project keeps `SecretRequirement` metadata (name, service, purpose, status, masked hint) for the UI.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .config import get_settings
from .domain import Project, SecretRequirement

if TYPE_CHECKING:
    from .orchestrator import Orchestrator

NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")
# Env reads in the POC's backend code: os.environ["X"], os.environ.get("X"), os.getenv("X")
ENV_READ = re.compile(r"""(?:os\.environ(?:\.get)?\s*[\[(]|os\.getenv\s*\(|environ\.get\s*\()\s*["']([A-Z][A-Z0-9_]+)["']""")


def store_path(pid: str) -> Path:
    return get_settings().data_dir / "secrets" / f"{pid}.json"


def load(pid: str) -> dict[str, str]:
    f = store_path(pid)
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write(pid: str, values: dict[str, str]) -> None:
    f = store_path(pid)
    f.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(f.parent, 0o700)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(values), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(f)


def mask(value: str) -> str:
    v = value.strip()
    return f"{v[:3]}…{v[-4:]}" if len(v) > 10 else "•" * len(v)


def is_secret_name(name: str) -> bool:
    return bool(NAME_RE.match(name)) and any(w in name for w in SECRET_WORDS)


def scan_workspace(root: Path) -> set[str]:
    """Secret-looking env vars the POC's backend reads (catches keys the plan didn't list)."""
    found: set[str] = set()
    for f in [*root.glob("app/**/*.py"), *root.glob("*.py")]:
        try:
            found |= {n for n in ENV_READ.findall(f.read_text(errors="replace", encoding="utf-8")) if is_secret_name(n)}
        except OSError:
            continue
    return found


def requirement(p: Project, name: str) -> SecretRequirement | None:
    return next((s for s in p.secrets if s.name == name), None)


def register(orch: "Orchestrator", p: Project, needs: list[dict[str, Any]] | list[str], asked_by: str,
             llm_flow: bool = False) -> list[str]:
    """Record keys the POC needs and ask the user for each new one (non-blocking: the build goes on).

    LLM_API_KEY belongs to the chat flow in pocllm.py once it has started (provider and model first, then the key,
    none for Sutradhar); only that flow (llm_flow=True) registers it."""
    from . import pocllm

    added = []
    for raw in needs or []:
        item = {"name": raw} if isinstance(raw, str) else dict(raw or {})
        name = str(item.get("name") or "").strip().upper()
        if not NAME_RE.match(name) or requirement(p, name):
            continue
        if name == pocllm.LLM_KEY and pocllm.owns_key(p) and not llm_flow:
            continue
        service = str(item.get("service") or "").strip() or name.split("_")[0].title()
        purpose = str(item.get("purpose") or "").strip()
        req = SecretRequirement(name=name, service=service, purpose=purpose,
                                status="provided" if name in load(p.id) else "missing")
        p.secrets.append(req)
        added.append(name)
        if req.status == "provided":
            continue
        text = (f"This POC uses {service} ({name})" + (f" for {purpose}" if purpose else "") + ". "
                f"Would you like to submit your own {service} key for it now, or give it later? "
                "PoC Studio never uses its own keys for the apps it builds; until you add one, that feature stays off.")
        q = orch_ask(orch, p, asked_by, text, name)
        req.question_id = q.id
    if added:
        orch.save(p)
        orch.bus.publish(p.id, "secrets", secrets=[s.model_dump() for s in p.secrets])
    return added


def orch_ask(orch: "Orchestrator", p: Project, asked_by: str, text: str, name: str):
    from .domain import Question

    q = Question(asked_by=asked_by, stage=p.stage, text=text, options=[], blocking=False, kind="secret",
                 secret_name=name, context="Your key is stored only on this machine and is given only to this POC.")
    p.questions.append(q)
    orch.bus.publish(p.id, "question", question=q.model_dump())
    return q


def set_value(orch: "Orchestrator", p: Project, name: str, value: str) -> SecretRequirement:
    value = value.strip()
    if not value:
        raise ValueError("empty key")
    req = requirement(p, name)
    if req is None:
        if not NAME_RE.match(name):
            raise ValueError("invalid key name")
        req = SecretRequirement(name=name, service=name.split("_")[0].title())
        p.secrets.append(req)
    values = load(p.id)
    values[name] = value
    _write(p.id, values)
    req.status, req.hint = "provided", mask(value)
    _close_question(orch, p, req, "provided (stored securely, not shown)")
    orch.save(p)
    orch.bus.publish(p.id, "secrets", secrets=[s.model_dump() for s in p.secrets])
    return req


def later(orch: "Orchestrator", p: Project, name: str) -> SecretRequirement:
    req = requirement(p, name)
    if req is None:
        raise KeyError(name)
    if req.status != "provided":
        req.status = "later"
    _close_question(orch, p, req, "later")
    orch.save(p)
    orch.bus.publish(p.id, "secrets", secrets=[s.model_dump() for s in p.secrets])
    return req


def remove(orch: "Orchestrator", p: Project, name: str) -> None:
    values = load(p.id)
    if values.pop(name, None) is not None:
        _write(p.id, values)
    if req := requirement(p, name):
        req.status, req.hint = "missing", ""
    orch.save(p)
    orch.bus.publish(p.id, "secrets", secrets=[s.model_dump() for s in p.secrets])


def _close_question(orch: "Orchestrator", p: Project, req: SecretRequirement, answer: str) -> None:
    if req.question_id and any(q.id == req.question_id and q.answer is None for q in p.questions):
        orch.answer_question(p.id, req.question_id, answer)


def env_for(p: Project) -> dict[str, str]:
    """Env vars for this POC: only the keys the user gave for this project."""
    values = load(p.id)
    return {s.name: values[s.name] for s in p.secrets if s.name in values}


def delete_project(pid: str) -> None:
    try:
        store_path(pid).unlink()
    except FileNotFoundError:
        pass
