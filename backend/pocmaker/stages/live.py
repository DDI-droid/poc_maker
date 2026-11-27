"""Live: the POC is deployed; chat messages become change requests -> build rounds -> redeploy."""

from __future__ import annotations

import re

from typing import TYPE_CHECKING

from ..domain import Project, Stage
from . import deploy, develop
from .. import gitpush

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator


# A merge command on its own ("merge it", "please merge the PR", "ok go ahead and merge"), not any text that
# mentions merging ("don't merge yet", "merge duplicate vendors into one row").
MERGE_CMD = re.compile(r"^\s*(?:(?:ok(?:ay)?|yes|yep|yeah|sure|please|pls|go ahead(?: and)?|looks good|lgtm|great|"
                       r"perfect|nice|cool|thanks|all good|works|done)[\s,!.]*)*(?:you can\s+|now\s+)?merge"
                       r"(?:\s+(?:it|this|that|now|please|pls|the\s+(?:pr|pull request|change|branch)|"
                       r"(?:in)?to\s+main))*[\s.!]*$", re.I)


async def change(orch: "Orchestrator", p: Project) -> None:
    msgs = develop.unhandled_user_messages(p)
    if not msgs:
        return
    if p.plan is None:
        orch.say(p, "There is no plan to change yet.")
        return
    # "merge it" in chat merges the open change pull request (the same as answering its question).
    pending = [q for q in p.questions if q.topic == "git-merge" and q.answer is None]
    if pending and (cmd := [m for m in msgs if MERGE_CMD.match(m)]):
        q = orch.answer_question(p.id, pending[-1].id, "Merge into main")
        await gitpush.on_answer(orch, p, q)
        msgs = [m for m in msgs if m not in cmd]
        if not msgs:
            return
    orch.status(p, "Turning your request into build tasks...")
    before = len((p.plan or {}).get("tasks", []))
    added = await develop._absorb(orch, p, msgs, [], 0)
    if not added and develop.deployable(p):
        if (p.deployment or {}).get("status") != "running":
            orch.set_stage(p, Stage.DEPLOY)
            await deploy.run(orch, p)
            orch.set_stage(p, Stage.LIVE)
        return
    # No new tasks but the last change broke the build ("try again"): another repair pass, not a silent no-op
    # and never a deploy of the broken code.
    orch.set_stage(p, Stage.DEVELOP)
    await develop.run(orch, p)
    if not develop.deployable(p):
        # Keep the version that works: a change that breaks the build is not deployed over it.
        running = (p.deployment or {}).get("status") == "running"
        orch.say(p, "I couldn't get the build working with that change, so I did not deploy it."
                 + (" The previous version is still running." if running else "")
                 + " Send another message to make me try again.", kind="build-update")
        orch.set_stage(p, Stage.LIVE)
        return
    orch.set_stage(p, Stage.DEPLOY)
    await deploy.run(orch, p)
    orch.set_stage(p, Stage.LIVE)
    if (p.deployment or {}).get("status") == "running":
        # The change goes to its own Bitbucket branch with a pull request (when publishing is on).
        await gitpush.publish(orch, p, title=change_title(p, before, msgs), summary="\n\n".join(msgs)[:3000])


def change_title(p: Project, before: int, msgs: list[str]) -> str:
    """Name a change after what it builds (its tasks), not the last message (box1: the branch was named after an
    agent's "Hi, just testing the connection" because that happened to be the last message)."""
    new = (p.plan or {}).get("tasks", [])[before:]
    titles = [str(t.get("title")) for t in new if t.get("source") == "user"] or [str(t.get("title")) for t in new]
    return ("; ".join(titles) or msgs[-1])[:80]
