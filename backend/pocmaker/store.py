"""Project persistence (one JSON file per project) and the per-project event bus (SSE fan-out)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import AsyncIterator

from .config import get_settings
from .domain import Event, Project, now


class ProjectStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or get_settings().data_dir) / "projects"
        self.root.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Project] = {}
        self._load_all()

    def _load_all(self) -> None:
        for f in self.root.glob("*/project.json"):
            try:
                p = Project.model_validate_json(f.read_text(encoding="utf-8"))
            except Exception:  # a corrupt file must not take the service down
                continue
            p.busy = False  # nothing survives a restart mid-step
            self._cache[p.id] = p

    def dir(self, project_id: str) -> Path:
        d = self.root / project_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def workspace(self, project_id: str) -> Path:
        """Where the generated POC's source code lives."""
        d = self.dir(project_id) / "workspace"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def create(self, name: str | None = None) -> Project:
        p = Project(name=name or "New POC")
        self._cache[p.id] = p
        self.save(p)
        return p

    def get(self, project_id: str) -> Project | None:
        return self._cache.get(project_id)

    def list(self) -> list[Project]:
        return sorted(self._cache.values(), key=lambda p: p.updated_at, reverse=True)

    def delete(self, project_id: str) -> None:
        self._cache.pop(project_id, None)
        f = self.root / project_id / "project.json"
        if f.exists():
            f.rename(f.with_suffix(".deleted.json"))

    def save(self, p: Project) -> None:
        if p.id not in self._cache:  # deleted: a pipeline still holding the object must not bring it back
            return
        p.updated_at = now()
        d = self.dir(p.id)
        tmp = d / "project.json.tmp"
        tmp.write_text(p.model_dump_json(indent=2), encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, d / "project.json")
                return
            except PermissionError:  # Windows: a scanner/indexer briefly holds the file; POSIX never gets here
                if attempt == 19:
                    raise
                time.sleep(0.05)


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[Event]]] = defaultdict(set)
        self._history: dict[str, list[Event]] = defaultdict(list)

    def publish(self, project_id: str, type_: str, **data) -> Event:
        ev = Event(type=type_, project_id=project_id, data=data)
        hist = self._history[project_id]
        hist.append(ev)
        if len(hist) > 500:
            del hist[:100]
        for q in list(self._subs[project_id]):
            q.put_nowait(ev)
        return ev

    async def subscribe(self, project_id: str) -> AsyncIterator[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue()
        self._subs[project_id].add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subs[project_id].discard(q)


def dumps(obj) -> str:
    return json.dumps(obj, default=str)
