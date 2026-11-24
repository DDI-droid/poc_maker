"""Live: the POC is deployed; chat messages become change requests -> build rounds -> redeploy."""

from __future__ import annotations

import re

from typing import TYPE_CHECKING

from ..domain import Project, Stage
from . import deploy, develop
from .. import gitpush

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator


async def change(orch: "Orchestrator", p: Project) -> None:
    msgs = develop.unhandled_user_messages(p)
    if not msgs:
        return
    if p.plan is None:
        orch.say(p, "There is no plan to change yet.")
        return
    # "merge it" in chat merges the open change pull request (the same as answering its question).
    pending = [q for q in p.questions if q.topic == "git-merge" and q.answer is None]
    if pending and any(re.search(r"\bmerge\b", m, re.I) for m in msgs):
        q = orch.answer_question(p.id, pending[-1].id, "Merge into main")
        await gitpush.on_answer(orch, p, q)
        return
    orch.status(p, "Turning your request into build tasks...")
    added = await develop._absorb(orch, p, msgs, [], 0)
    if not added:
        if (p.deployment or {}).get("status") != "running":
            orch.set_stage(p, Stage.DEPLOY)
            await deploy.run(orch, p)
            orch.set_stage(p, Stage.LIVE)
        return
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
        await gitpush.publish(orch, p, title=msgs[-1][:80], summary="\n\n".join(msgs)[:3000])
