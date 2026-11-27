"""Which model a generated POC's own AI features use, chosen by the user in chat.

When the plan gives the POC AI features (it needs LLM_API_KEY), PoC Studio asks in chat, step by step:
1. provider: DPA's Sutradhar (on-prem), OpenAI, or another OpenAI-compatible endpoint (then its base URL);
2. model: options from the provider's live /models list when it answers, else its default;
3. key: a masked key field in the chat (stored like every POC key, outside the project, never as message text).
   Sutradhar runs inside DPA's network without auth, so no key is asked unless settings.sutradhar_key_required.

The choice lands in Project.poc_llm and becomes the POC's LLM_BASE_URL / LLM_MODEL (see deploy._app_env). Questions
are non-blocking: the build goes on (the POC reads the settings at runtime), and an answer that arrives after the
POC is live restarts it with the new settings. PoC Studio's own provider keys are never used.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import httpx

from . import secrets
from .domain import Project, Question

if TYPE_CHECKING:
    from .orchestrator import Orchestrator

LLM_KEY = "LLM_API_KEY"
SUTRADHAR = "DPA Sutradhar (on-prem: data stays inside DPA)"
OPENAI = "OpenAI"
OTHER = "Another OpenAI-compatible endpoint"
OPENAI_URL = "https://api.openai.com/v1"
OPENAI_MODELS = ["gpt-6-luna"]
NO_KEY = "not-needed"  # placeholder so the POC turns its AI feature on against an endpoint without auth
URL_RE = re.compile(r"^https?://[^\s/]+(/\S*)?$")


def _settings():
    from .config import get_settings

    return get_settings()


def needs_llm(needs: list[Any]) -> bool:
    return any((n if isinstance(n, str) else (n or {}).get("name", "")).strip().upper() == LLM_KEY for n in needs or [])


def owns_key(p: Project) -> bool:
    """Once the chat flow has started it owns LLM_API_KEY: the key is asked for (or not, for Sutradhar) only after
    the provider and model are chosen, never by the plan's or the deploy scan's generic key request."""
    return bool(p.poc_llm)


def _ask(orch: "Orchestrator", p: Project, topic: str, text: str, options: list[str], context: str = "") -> Question:
    q = Question(asked_by="orchestrator", stage=p.stage, text=text, options=options, blocking=False, topic=topic,
                 context=context)
    p.questions.append(q)
    orch.save(p, broadcast=False)
    orch.bus.publish(p.id, "question", question=q.model_dump())
    return q


def start(orch: "Orchestrator", p: Project, purpose: str = "") -> bool:
    """Ask which provider the POC's AI should use (once per project). True if the chat flow now owns the key."""
    if owns_key(p):
        return True
    p.poc_llm = {"asked": "provider", "purpose": purpose}
    orch.say(p, "This POC has AI features" + (f" ({purpose})" if purpose else "")
             + ". Which model should it use? It can run on DPA's own Sutradhar, OpenAI, or any other "
             "OpenAI-compatible endpoint. The build carries on while you decide.", kind="llm-setup")
    _ask(orch, p, "llm-provider", "Which model provider should this POC's AI features use?", [SUTRADHAR, OPENAI, OTHER],
         "Sutradhar keeps the POC's data inside DPA's network.")
    return True


async def models(base_url: str, key: str | None = None) -> list[str]:
    """Model ids the endpoint lists (best effort, a few seconds at most)."""
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(base_url.rstrip("/") + "/models",
                            headers={"Authorization": f"Bearer {key}"} if key else {})
            r.raise_for_status()
            return [str(m["id"]) for m in r.json().get("data", []) if m.get("id")][:8]
    except Exception:
        return []


async def on_answer(orch: "Orchestrator", p: Project, q: Question) -> None:
    """Advance the chat flow after the user answers one of its questions."""
    answer = (q.answer or "").strip()
    s = _settings()
    if q.topic == "llm-provider":
        low = answer.lower()
        if "sutradhar" in low or low.startswith("dpa"):
            p.poc_llm.update(provider="sutradhar", base_url=s.sutradhar_base_url, asked="model")
        elif "openai" in low and "compatible" not in low:
            p.poc_llm.update(provider="openai", base_url=OPENAI_URL, asked="model")
        else:
            p.poc_llm.update(provider="other", asked="base_url")
            _ask(orch, p, "llm-base-url", "What is the endpoint's base URL? (OpenAI-compatible, e.g. "
                 "http://host:8000/v1)", [], "It must be reachable from where the POC runs.")
            return
        await _ask_model(orch, p)
    elif q.topic == "llm-base-url":
        if not URL_RE.match(answer):
            _ask(orch, p, "llm-base-url", f"'{answer[:80]}' is not a URL. What is the endpoint's base URL "
                 "(starting with http:// or https://)?", [])
            return
        p.poc_llm.update(base_url=answer.rstrip("/"), asked="model")
        await _ask_model(orch, p)
    elif q.topic == "llm-model":
        if not answer:
            return
        p.poc_llm.update(model=answer, asked="")
        provider = p.poc_llm.get("provider", "")
        label = {"sutradhar": "DPA Sutradhar", "openai": "OpenAI"}.get(provider, p.poc_llm.get("base_url", ""))
        if provider == "sutradhar" and not s.sutradhar_key_required:
            orch.say(p, f"The POC will use **{answer}** on {label}. It runs inside DPA's network, so no key is needed.",
                     kind="llm-setup")
        else:
            orch.say(p, f"The POC will use **{answer}** on {label}. Add its key below; it is stored only on this "
                     "machine and given only to this POC.", kind="llm-setup")
            secrets.register(orch, p, [{"name": LLM_KEY, "service": label, "purpose": p.poc_llm.get("purpose", "")}],
                             asked_by="orchestrator", llm_flow=True)
        orch.save(p)
        _restart_if_live(orch, p)


async def _ask_model(orch: "Orchestrator", p: Project) -> None:
    s = _settings()
    provider, base = p.poc_llm.get("provider"), p.poc_llm.get("base_url", "")
    listed = await models(base) if provider != "openai" else []
    default = {"sutradhar": s.sutradhar_model, "openai": OPENAI_MODELS[0]}.get(provider, "")
    options = list(dict.fromkeys(([default] if default else []) + (OPENAI_MODELS if provider == "openai" else listed)))
    if provider == "sutradhar" and listed and default not in listed:
        options = listed  # the configured default isn't served there: offer what is
    orch.save(p)
    _ask(orch, p, "llm-model", "Which model?" + ("" if options else " (type its id)"), options[:6])


def env(p: Project) -> dict[str, str]:
    """Non-secret model settings for the POC (the key itself comes from the secret store)."""
    c = p.poc_llm
    if not c.get("model"):
        return {}
    out = {"LLM_BASE_URL": c.get("base_url", ""), "LLM_MODEL": c["model"]}
    if c.get("provider") == "sutradhar" and not _settings().sutradhar_key_required:
        out[LLM_KEY] = NO_KEY
    return out


def _restart_if_live(orch: "Orchestrator", p: Project) -> None:
    from .stages import develop

    if (p.deployment or {}).get("status") != "running" or not develop.deployable(p):
        return  # nothing running, or the last change broke the build: keep the working version
    from .stages import deploy

    async def restart(proj: Project) -> None:
        orch.status(proj, "Restarting the POC with its new model settings...")
        await deploy.run(orch, proj)

    orch.run(p.id, restart)
