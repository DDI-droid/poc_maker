"""Pipeline stages. Each runner is `async def run(orch, project)`; RUNNERS lists the ones that are built."""

from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

from ..domain import Project, Stage

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

Runner = Callable[["Orchestrator", Project], Awaitable[None]]

RUNNERS: dict[Stage, Runner] = {}
