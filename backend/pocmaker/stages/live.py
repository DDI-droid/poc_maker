"""Live: the POC is deployed; chat messages become change requests -> build rounds -> redeploy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..domain import Project, Stage
from . import deploy, develop

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator


async def change(orch: "Orchestrator", p: Project) -> None:
    msgs = develop.unhandled_user_messages(p)
    if not msgs:
        return
    if p.plan is None:
        orch.say(p, "There is no plan to change yet.")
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
    orch.set_stage(p, Stage.DEPLOY)
    await deploy.run(orch, p)
    orch.set_stage(p, Stage.LIVE)
