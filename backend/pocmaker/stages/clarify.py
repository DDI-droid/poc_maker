"""Clarification: the orchestrator talks with the user until it can write a solid brief.

Minimal interaction: at most `max_clarify_rounds` rounds of at most 3 questions each; anything still unknown
becomes an explicit assumption. The user can say "go ahead" at any point.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..costs import set_scope
from ..domain import Brief, Project, Stage

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

SYSTEM = """You are the orchestrator of PoC Studio, which turns an idea into a working, good-looking, deployed
proof-of-concept with as little back-and-forth as possible.

Read the conversation and the user's attachments (digests of their images, videos, PDFs, documents, slides).
Decide whether you know enough to build a convincing POC.

- If key facts are missing (who it is for, the core flows, what data it uses, must-have features, look and feel),
  ask at most 3 short, specific questions. Offer 2-4 likely answers for each so the user can just click one.
  Never ask about anything you can reasonably assume; never ask what the attachments already answer.
- Never ask about the tech stack, framework, language or hosting: every POC is built as a FastAPI (Python) backend
  + React (Vite, TypeScript) frontend with SQLite, deployed in Docker. Offering other choices promises what the
  build can't deliver. Ask about what the product does, not how it is built.
- Never ask which AI model, provider or API key the POC should use: that is asked separately after the plan (with DPA's
  own Sutradhar as an option), and keys never go in chat. Record "uses an AI model" in the brief if a feature needs one.
- If the user wants real data sources that need accounts or API keys they haven't provided (Google Places, social
  APIs, paid data feeds), ask whether the app should show clearly labelled sample data until those sources are
  connected. Without that, the delivered app has nothing to show (box1: a real-sources-only app went live empty).
  Record the answer in the brief.
- If you know enough, or the user says to go ahead, or {rounds_left} is 0, produce the brief. Record every guess you
  made under "assumptions".

JSON schema:
{{"action": "ask", "message": "<one friendly sentence summarising what you understood so far>",
  "questions": [{{"q": "<question>", "options": ["<answer>", "..."]}}]}}
or
{{"action": "ready", "message": "<short summary of what will be built>",
  "brief": {{"title": "<short product name>", "one_liner": "...", "problem": "...", "users": "...",
            "core_features": ["..."], "data_sources": ["..."], "ui_style": "...",
            "tech_constraints": ["..."], "success_criteria": ["..."], "assumptions": ["..."]}}}}

Questions rounds left: {rounds_left}.{must_ask}"""

MUST_ASK = (
    "\nThis is the first turn: you MUST use action \"ask\". First descriptions are never complete; ask the "
    "questions whose answers would most change what gets built."
)
GO_AHEAD = ("go ahead", "just build", "build it", "proceed", "your call", "skip", "best assumptions", "no more questions")


async def step(orch: "Orchestrator", p: Project) -> None:
    if p.stage == Stage.INTAKE:
        orch.set_stage(p, Stage.CLARIFY)
    rounds_left = max(orch.settings.max_clarify_rounds - p.clarify_rounds, 0)
    orch.status(p, "Understanding your idea...")
    user = (
        f"## Conversation\n{orch.transcript(p)}\n\n## Attachments\n{orch.attachment_digests(p)}"
    )
    last_user = next((m.content.lower() for m in reversed(p.messages) if m.role == "user"), "")
    go_ahead = any(k in last_user for k in GO_AHEAD)
    if go_ahead:
        rounds_left = 0
    must_ask = MUST_ASK if p.clarify_rounds == 0 and not go_ahead and rounds_left > 0 else ""
    out = await orch.llm.complete_json(
        "orchestrator", SYSTEM.format(rounds_left=rounds_left, must_ask=must_ask), user, purpose="clarify:turn"
    )
    if must_ask and not (out.get("action") == "ask" and out.get("questions")):
        # Small models skip the questions; insist once, in code rather than hope.
        out = await orch.llm.complete_json(
            "orchestrator", SYSTEM.format(rounds_left=rounds_left, must_ask=must_ask),
            user + "\n\nYou must reply with action \"ask\" and 2-3 questions, each with 2-4 options.",
            purpose="clarify:insist-questions",
        )

    if out.get("action") == "ask" and out.get("questions") and rounds_left > 0:
        p.clarify_rounds += 1
        qs = [
            {"q": str(q.get("q", q) if isinstance(q, dict) else q), "options": [str(o) for o in (q.get("options") or [])][:4] if isinstance(q, dict) else []}
            for q in out["questions"][:3]
        ]
        body = out.get("message", "A few quick questions:").strip()
        body += "\n\n" + "\n".join(f"{i}. {q['q']}" for i, q in enumerate(qs, 1))
        orch.say(p, body, kind="clarify", questions=qs)
        orch.status(p, "Waiting for your answers (or say \"go ahead\").")
        return

    if not out.get("brief"):
        out = await orch.llm.complete_json(
            "orchestrator", SYSTEM.format(rounds_left=0, must_ask=""),
            user + "\n\nNo more questions are allowed. Produce the brief now (action \"ready\").",
            purpose="clarify:force-brief",
        )
    brief = Brief.model_validate(out.get("brief") or {})
    p.brief = brief
    if not p.name_locked:  # a name someone gave the channel stays
        p.name = brief.title or p.name
    set_scope(project_name=p.name)  # cost ledger: later calls in this step carry the real name
    orch.save(p)
    orch.say(p, out.get("message") or f"Got it. Building **{brief.title}**.", kind="brief", brief=brief.model_dump())
    orch.bus.publish(p.id, "brief", brief=brief.model_dump())
    await orch.advance(p)
