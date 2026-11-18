"""Pipeline stages. Each runner is `async def run(orch, project)`; RUNNERS lists the ones that are built."""

from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

from ..domain import Project, Stage

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

Runner = Callable[["Orchestrator", Project], Awaitable[None]]

def _runners() -> dict[Stage, Runner]:
    from . import deploy, develop, plan, survey

    return {Stage.SURVEY: survey.run, Stage.PLAN: plan.run, Stage.DEVELOP: develop.run, Stage.DEPLOY: deploy.run}


class _Lazy(dict):
    """Imports stage modules on first use (they import the orchestrator's dependencies)."""

    def get(self, key, default=None):  # type: ignore[override]
        if not self:
            self.update(_runners())
        return super().get(key, default)


RUNNERS: dict[Stage, Runner] = _Lazy()
