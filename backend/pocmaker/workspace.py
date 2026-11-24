"""File and shell tools for coding agents, confined to one project's workspace directory.

Paths are resolved inside the workspace (no `..` escapes, no absolute paths). Each agent may write only files
it owns or files no other active task owns, so parallel agents never clobber each other.
Shell commands run with the workspace as cwd, a timeout, and a trimmed output.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any

from . import sandbox
from .agents import S, Tool, obj
from .sandbox import clean_env

SKIP_DIRS = {"node_modules", ".git", ".venv", "__pycache__", "dist", "build", ".next"}
MAX_READ = 20_000
RUN_TIMEOUT_MAX = 900.0  # seconds; the run tool caps what agents ask for
BLOCKED_CMD = re.compile(r"(\brm\s+-rf\s+/(?!\S)|\bsudo\b|\bshutdown\b|\breboot\b|\bmkfs\b|:\(\)\s*\{|\bdd\s+if=)")


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        # path -> task id that owns it (set by the develop stage for the current round)
        self.owners: dict[str, str] = {}
        # Path (or "dir/" prefix) -> the only writer allowed, whatever the round: the contracts belong to the
        # planner and the acceptance tests to the tester, so a coder or the integrator can't bend them to pass.
        self.protected: dict[str, str] = {}
        # Writer -> the only path prefixes it may write (the tester writes tests, nothing else).
        self.confine: dict[str, tuple[str, ...]] = {}
        # Extra paths sandboxed commands may read (e.g. the real workspace's venv when running in a throwaway copy).
        self.ro_binds: list[Path] = []

    def resolve(self, rel: str) -> Path:
        rel = (rel or ".").strip().lstrip("/").replace("\\", "/")
        p = (self.root / rel).resolve()
        if p != self.root and not p.is_relative_to(self.root):
            raise PermissionError(f"path escapes the workspace: {rel}")
        return p

    def tree(self, rel: str = ".", limit: int = 300) -> list[str]:
        base = self.resolve(rel)
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            # The user's shared files have their own index (data/uploads/INDEX.md); listing hundreds of them here
            # would push the POC's own code out of the listing.
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                                 and not (d == "uploads" and Path(dirpath).resolve() == (self.root / "data").resolve()))
            for f in sorted(filenames):
                out.append((Path(dirpath) / f).relative_to(self.root).as_posix())
                if len(out) >= limit:
                    return out + ["...(truncated)"]
        return out

    def read(self, rel: str) -> str:
        p = self.resolve(rel)
        if not p.is_file():
            return f"error: no such file {rel}"
        text = p.read_text(errors="replace", encoding="utf-8")
        return text if len(text) <= MAX_READ else text[:MAX_READ] + f"\n...[truncated at {MAX_READ} chars]"

    def can_write(self, rel: str, task_id: str) -> str | None:
        key = self.resolve(rel).relative_to(self.root).as_posix()
        if (allowed := self.confine.get(task_id)) and not key.startswith(allowed):
            return f"error: you may only write under {', '.join(allowed)}"
        for prefix, keeper in self.protected.items():
            if (key == prefix or key.startswith(prefix.rstrip("/") + "/")) and keeper != task_id:
                return (f"error: {key} belongs to the {keeper} and is read-only for you; if it is wrong, say so in "
                        "your finish notes")
        owner = self.owners.get(key)
        if owner and owner != task_id:
            return f"error: {key} is owned by task {owner}; ask the orchestrator via your finish notes instead"
        return None

    def write(self, rel: str, content: str, task_id: str) -> str:
        if err := self.can_write(rel, task_id):
            return err
        p = self.resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"wrote {p.relative_to(self.root)} ({len(content)} chars)"

    def edit(self, rel: str, old: str, new: str, task_id: str) -> str:
        if err := self.can_write(rel, task_id):
            return err
        p = self.resolve(rel)
        if not p.is_file():
            return f"error: no such file {rel}"
        text = p.read_text(encoding="utf-8")
        n = text.count(old)
        if n != 1:
            return f"error: old text found {n} times; it must match exactly once"
        p.write_text(text.replace(old, new), encoding="utf-8")
        return f"edited {rel}"

    async def run(self, cmd: str, timeout: float = 180) -> str:
        if BLOCKED_CMD.search(cmd):
            return "error: command blocked by the workspace policy"
        # Never os.environ: it holds PoC Studio's own provider keys (loaded from .env). On Linux with bubblewrap the
        # command also runs in a filesystem sandbox where only this workspace is writable.
        env = clean_env({"CI": "1", "npm_config_yes": "true"})
        try:
            argv = sandbox.shell(cmd, self.root, ro=self.ro_binds)
        except sandbox.SandboxUnavailable as e:
            return f"error: {e}"
        pipes = {"cwd": self.root, "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.STDOUT, "env": env}
        proc = await (asyncio.create_subprocess_exec(*argv, **pipes) if argv else asyncio.create_subprocess_shell(cmd, **pipes))
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return f"error: timed out after {timeout:.0f}s"
        text = out.decode(errors="replace")
        if len(text) > 6000:
            text = text[:2000] + "\n...\n" + text[-4000:]
        return f"exit {proc.returncode}\n{text}"

    def tools(self, task_id: str, allow_shell: bool = True) -> list[Tool]:
        async def _list(a: dict[str, Any]) -> Any:
            return self.tree(a.get("path", "."))

        async def _read(a: dict[str, Any]) -> Any:
            return self.read(a.get("path", ""))

        async def _write(a: dict[str, Any]) -> Any:
            return self.write(a.get("path", ""), a.get("content", ""), task_id)

        async def _edit(a: dict[str, Any]) -> Any:
            return self.edit(a.get("path", ""), a.get("old", ""), a.get("new", ""), task_id)

        async def _run(a: dict[str, Any]) -> Any:
            # Seconds, capped: models often pass milliseconds (box1 run: timeout=120000, i.e. 33 hours).
            try:
                timeout = float(a.get("timeout") or 180)
            except (TypeError, ValueError):
                timeout = 180.0
            return await self.run(a.get("command", ""), min(max(timeout, 1.0), RUN_TIMEOUT_MAX))

        tools = [
            Tool("list_files", "List files in the workspace (or a sub-directory).", {"type": "object", "properties": {"path": S}}, _list),
            Tool("read_file", "Read a workspace file.", obj({"path": S}), _read),
            Tool("write_file", "Create or overwrite a workspace file with the full content.", obj({"path": S, "content": S}), _write),
            Tool("edit_file", "Replace one exact snippet in a file (old must occur exactly once).", obj({"path": S, "old": S, "new": S}), _edit),
        ]
        if allow_shell:
            tools.append(Tool("run", "Run a shell command in the workspace root (e.g. 'python -m py_compile app.py', "
                              "'npm install', 'npm run build'). timeout is in seconds (default 180, max 900). Returns exit code and output.",
                              {"type": "object", "properties": {"command": S, "timeout": {"type": "number"}}, "required": ["command"]}, _run))
        return tools
