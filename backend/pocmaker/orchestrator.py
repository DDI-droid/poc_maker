"""The orchestrator: owns a project's pipeline and moves it through the stages.

intake -> clarify (chat with the user) -> survey -> plan -> develop -> deploy -> live (chat keeps iterating)

Each stage lives in its own module under `stages/`; this class holds the shared services (store, events, LLM,
question broker), runs at most one pipeline task per project, and routes user messages to the right place.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Awaitable, Callable

from .config import get_settings
from .costs import cost_scope, set_scope
from .connectors import get_connectors
from .domain import Attachment, Message, Project, Question, Stage, now
from .ingest import ingest, ingest_archive, is_archive
from .llm import LLM
from .store import EventBus, ProjectStore

log = logging.getLogger(__name__)


# Messages that ask for nothing: a connection test, or a bare greeting/thanks once the build has started.
TESTING = re.compile(r"\b(no changes? (requested|needed)|just testing|testing (the |my )?connection|connection test|"
                     r"no action (needed|required)|please ignore|ignore this)\b", re.I)
GREETING = re.compile(r"^\W*(hi|hello|hey|thanks|thank you|thx|ok(ay)?|cool|great|nice|perfect)\W*$", re.I)


def not_a_request(text: str, stage: Stage) -> bool:
    if TESTING.search(text):
        return True
    # In intake/clarify a short "ok" may answer a question; later it asks for nothing.
    return stage not in (Stage.INTAKE, Stage.CLARIFY) and bool(GREETING.match(text))


class Orchestrator:
    def __init__(self, store: ProjectStore, bus: EventBus, llm: LLM) -> None:
        self.store, self.bus, self.llm = store, bus, llm
        self.settings = get_settings()
        self.connectors = get_connectors()
        self._tasks: dict[str, asyncio.Task] = {}
        self._waiters: dict[str, asyncio.Future[str]] = {}  # question id -> future
        self._locks: dict[str, asyncio.Lock] = {}
        self._pending: set[str] = set()  # projects with user messages that arrived mid-step
        # Other steps requested while one was running (e.g. a redeploy after a key was saved); run in order after it.
        self._queued: dict[str, list[Callable[[Project], Awaitable[None]]]] = {}
        # One global cap on concurrently running agents (a local model serves them one by one anyway).
        self.agent_semaphore = asyncio.Semaphore(self.settings.max_parallel_agents)
        self.agent_tasks: dict[str, set[asyncio.Task]] = {}  # project id -> its running agents (see agents.launch)
        self.absorbing: set[str] = set()  # projects whose build rounds still take new requests (develop.run)

    # ---------- helpers used by every stage ----------

    def lock(self, pid: str) -> asyncio.Lock:
        return self._locks.setdefault(pid, asyncio.Lock())

    def save(self, p: Project, *, broadcast: bool = True) -> None:
        self.store.save(p)
        if broadcast:
            self.bus.publish(p.id, "project", project=summary(p))

    def status(self, p: Project, line: str) -> None:
        p.status_line = line
        self.save(p, broadcast=False)
        self.bus.publish(p.id, "status", status_line=line, busy=p.busy, stage=p.stage.value)

    def set_stage(self, p: Project, stage: Stage) -> None:
        p.stage = stage
        set_scope(stage=stage.value)  # cost attribution for the rest of this pipeline step
        self.save(p)
        self.bus.publish(p.id, "stage", stage=stage.value)

    def publish_run(self, p: Project, run) -> None:
        self.bus.publish(p.id, "run", run=run.model_dump())

    def say(self, p: Project, content: str, **meta) -> Message:
        m = Message(role="assistant", content=content, meta=meta)
        p.messages.append(m)
        self.save(p, broadcast=False)
        self.bus.publish(p.id, "message", message=m.model_dump())
        return m

    async def ask_user(
        self,
        p: Project,
        asked_by: str,
        text: str,
        *,
        options: list[str] | None = None,
        blocking: bool = True,
        blocks: list[str] | None = None,
        context: str = "",
        wait: bool = True,
    ) -> str | Question:
        """Raise a question as a UI notification. With wait=True, suspend until the user answers."""
        q = Question(asked_by=asked_by, stage=p.stage, text=text, options=options or [], blocking=blocking,
                     blocks=blocks or [], context=context)
        p.questions.append(q)
        self.save(p, broadcast=False)
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._waiters[q.id] = fut
        self.bus.publish(p.id, "question", question=q.model_dump())
        if not wait:
            return q
        return await fut

    def answer_question(self, pid: str, qid: str, answer: str) -> Question:
        p = self._project(pid)
        q = next((q for q in p.questions if q.id == qid), None)
        if q is None:
            raise KeyError(qid)
        if q.answer is None:
            q.answer, q.answered_at = answer, now()
            self.save(p, broadcast=False)
            self.bus.publish(pid, "answer", question=q.model_dump())
        fut = self._waiters.pop(qid, None)
        if fut and not fut.done():
            fut.set_result(answer)
        return q

    def pending_answer(self, qid: str) -> asyncio.Future[str] | None:
        return self._waiters.get(qid)

    def transcript(self, p: Project, limit: int = 30) -> str:
        att = {a.id: a for a in p.attachments}
        lines = []
        for m in p.messages[-limit:]:
            if m.role == "system":
                continue
            files = ", ".join(att[i].filename for i in m.attachments if i in att)
            who = m.role.upper()
            if m.role == "user" and (a := m.meta.get("author")):  # several people (and their agents) share a POC
                who = f"USER ({a.get('name', '')})"
            lines.append(f"{who}: {m.content}" + (f"  [attached: {files}]" if files else ""))
        return "\n".join(lines)

    def attachment_digests(self, p: Project, per_file: int = 4000, budget: int = 160_000) -> str:
        """Digests of every shared file within a total character budget (~40K tokens).

        Many files (e.g. a zip of documents) shrink each file's share instead of producing a huge, costly prompt;
        archives come first as an index of their contents."""
        if not p.attachments:
            return "(no attachments)"
        archives = [a for a in p.attachments if a.kind == "archive"]
        files = [a for a in p.attachments if a.kind != "archive"]
        parts = [f"### {a.filename} (archive)\n{a.digest[:8000]}" for a in archives]
        used = sum(len(x) for x in parts)
        remaining = max(budget - used, 20_000)
        budget = used + remaining
        # Each file's share of the budget, but at least a readable excerpt; files that no longer fit are listed by
        # name only, so the total stays within the budget however many files there are.
        share = max(300, min(per_file, remaining // max(len(files), 1)))
        rest: list[Attachment] = []
        for i, a in enumerate(files):
            text = a.digest if len(a.digest) <= share else a.digest[:share] + f"\n...[{len(a.digest):,} chars; truncated]"
            part = f"### {a.filename} ({a.kind})\n{text}"
            if used + len(part) > budget:
                rest = files[i:]
                break
            parts.append(part)
            used += len(part) + 2
        if rest:
            names = "\n".join(f"- {a.filename} ({a.kind}, {a.size:,} bytes)" for a in rest)
            room = max(budget - used, 2000)
            parts.append(f"### {len(rest)} more files (names only; over the prompt budget)\n"
                         + (names if len(names) <= room else names[:room] + "\n...[list truncated]"))
        return "\n\n".join(parts)

    def _project(self, pid: str) -> Project:
        p = self.store.get(pid)
        if p is None:
            raise KeyError(pid)
        return p

    # ---------- entry points from the API ----------

    async def add_files(self, pid: str, files: list[tuple[str, bytes, str | None]]) -> list[Attachment]:
        p = self._project(pid)
        out = []
        for name, data, mime in files:
            self.status(p, f"Reading {name}...")
            with cost_scope(project_id=pid, project_name=p.name, stage=p.stage.value, agent="ingest",
                            purpose_detail=name):
                if is_archive(name, mime):
                    atts = await ingest_archive(self.llm, self.store.dir(pid), name, data,
                                                progress=lambda line: self.status(p, line))
                else:
                    atts = [await ingest(self.llm, self.store.dir(pid), name, data, mime)]
            for att in atts:
                p.attachments.append(att)
                out.append(att)
                self.bus.publish(pid, "attachment", attachment=att.model_dump())
        self.save(p)
        return out

    async def user_message(self, pid: str, text: str, attachment_ids: list[str],
                           author: dict[str, str] | None = None) -> Message:
        """A message from the user, a colleague the POC is shared with, or one of their agents (author)."""
        p = self._project(pid)
        m = Message(role="user", content=text, attachments=attachment_ids, meta={"author": author} if author else {})
        p.messages.append(m)
        if not_a_request(text, p.stage):
            # box1: two agents' "just testing the connection, no change requested" were acknowledged as work.
            m.meta["handled"] = True
            self.save(p, broadcast=False)
            self.bus.publish(pid, "message", message=m.model_dump())
            if TESTING.search(text):
                self.say(p, "Connected ✓. Nothing to build; post a request here whenever you want a change.", kind="ack")
            return m
        self.save(p, broadcast=False)
        self.bus.publish(pid, "message", message=m.model_dump())
        task = self._tasks.get(pid)
        if task and not task.done() and p.stage not in (Stage.INTAKE, Stage.CLARIFY):
            self.say(p, self.ack_text(p), kind="ack")
        self.run(pid, self._route_message)
        return m

    def ack_text(self, p: Project) -> str:
        """Say what will actually happen to a message that arrives mid-step (box1: "I'll fold this in at the next
        checkpoint" was posted for a request that arrived after the build rounds, and only applied after deploy)."""
        if p.stage == Stage.DEVELOP and p.id in self.absorbing:
            return "Got it. I'll add this to the build at its next round."
        if p.stage in (Stage.SURVEY, Stage.PLAN):
            return "Got it. I'll take this into account in the plan and the build."
        return ("Got it. This build is past the point where it can take changes, so I'll apply this as a change "
                "right after it's done.")

    def cancel(self, pid: str) -> None:
        """Stop a project's running step and drop anything queued for it."""
        self._pending.discard(pid)
        self._queued.pop(pid, None)
        task = self._tasks.pop(pid, None)
        if task and not task.done():
            task.cancel()
        for t in self.agent_tasks.pop(pid, set()):
            t.cancel()

    def run(self, pid: str, step: Callable[[Project], Awaitable[None]]) -> None:
        """Start a pipeline step, or queue it behind the one already running.

        A queued message step collapses into one pass (that pass reads every new message); any other step (e.g. a
        restart with new keys) is kept and runs after the current one, once per kind of step."""
        task = self._tasks.get(pid)
        if task and not task.done():
            if step == self._route_message:
                self._pending.add(pid)
            else:
                queue = self._queued.setdefault(pid, [])
                key = getattr(step, "__qualname__", None)
                if key is None or all(getattr(s, "__qualname__", None) != key for s in queue):
                    queue.append(step)
            return
        self._tasks[pid] = asyncio.create_task(self._guard(pid, step))

    async def _guard(self, pid: str, step: Callable[[Project], Awaitable[None]]) -> None:
        p = self._project(pid)
        p.busy = True
        p.error = None  # a new step is the retry of whatever failed before ("send a message to retry")
        self.save(p)
        set_scope(project_id=pid, project_name=p.name, stage=p.stage.value)  # this task's cost attribution
        try:
            await step(p)
            # Messages that arrived while the step ran get their own pass (clarify answers, change requests), and
            # steps queued meanwhile run in order.
            while pid in self._pending or self._queued.get(pid):
                if pid in self._pending:
                    self._pending.discard(pid)
                    await self._route_message(p)
                else:
                    await self._queued[pid].pop(0)(p)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # surface every failure in the UI instead of dying silently
            log.exception("pipeline step failed for %s", pid)
            p.error = str(e)[:500]
            self.say(p, f"Something went wrong: {e}. Send a message to retry.", error=True)
        finally:
            p.busy = False
            self.save(p)
            self.bus.publish(pid, "status", status_line=p.status_line, busy=False, stage=p.stage.value)

    async def _route_message(self, p: Project) -> None:
        from .stages import clarify, live

        if p.stage in (Stage.INTAKE, Stage.CLARIFY):
            for m in p.messages:
                if m.role == "user":
                    m.meta["handled"] = True
            await clarify.step(self, p)
        elif p.stage == Stage.LIVE:
            await live.change(self, p)  # change request -> build rounds -> redeploy
        elif p.brief is not None:
            await self.advance(p)  # pipeline was idle mid-way (restart/failure): continue; develop absorbs the message

    async def advance(self, p: Project) -> None:
        """Run the stages after clarification in order, as far as they are implemented."""
        from . import stages

        order = [Stage.SURVEY, Stage.PLAN, Stage.DEVELOP, Stage.DEPLOY]
        start = order.index(p.stage) if p.stage in order else 0
        for stage in order[start:]:
            runner = stages.RUNNERS.get(stage)
            if runner is None:
                self.set_stage(p, stage)
                self.status(p, f"{stage.value.title()} stage is not built yet.")
                return
            self.set_stage(p, stage)
            await runner(self, p)
            if stage == Stage.DEVELOP:
                from .stages import develop

                if not develop.deployable(p):
                    # The build still fails after the repair passes: never deploy a known-broken app. Stay in Develop;
                    # a message or /resume repairs again.
                    self.status(p, "The build still fails, so it was not deployed. Send a message to try again.")
                    return
        if (p.deployment or {}).get("status") == "failed":
            # Not live: stay in Deploy so a message or /resume retries it (box1 run: a failed deploy showed as Live).
            self.status(p, "Deployment failed. Send a message (or resume) to try again.")
            return
        self.set_stage(p, Stage.LIVE)
        from . import docs, gitpush

        await gitpush.publish(self, p)  # first live build -> its own Bitbucket repo, branch main (when enabled)
        docs.offer(self, p)  # "Your POC is live: want a user guide with screenshots / how it works?"


def summary(p: Project) -> dict:
    return {
        "id": p.id,
        "name": p.name,
        "stage": p.stage.value,
        "busy": p.busy,
        "status_line": p.status_line,
        "updated_at": p.updated_at,
        "open_questions": sum(1 for q in p.questions if q.answer is None),
        "deployment": p.deployment,
        "owner": p.owner,
        "shared": bool(p.members),
    }
