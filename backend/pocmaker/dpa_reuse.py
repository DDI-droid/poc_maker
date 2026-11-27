"""DPA code reuse: the survey's picked DPA files are copied into the build, and the plan adapts them.

The survey agents can open DPA's Bitbucket repos (dpa_repo / dpa_list / dpa_read); coding agents can't. Without this,
the plan agent saw DPA code it recommended as "unavailable" and re-invented it (box1, CuisineScope: "avoid dependence
on unavailable DPA repository"). Now:

1. survey: `pick_files` records the DPA files worth reusing (survey["dpa_files"]): the paths the synthesis named in
   dpa_assets, else the files the survey agents actually read with dpa_read.
2. plan: `plan_note` tells the planner those files will be in the workspace under vendor/dpa/<repo>/<path> and that
   at least one task must adapt them; the list is kept as plan["dpa_files"].
3. develop: `fetch` copies them (once) into vendor/dpa through the connector, so the allowlist still applies, and
   marks vendor/dpa read-only for every agent (they adapt it into app/, they don't edit the reference copy).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .domain import Project
    from .orchestrator import Orchestrator
    from .workspace import Workspace

log = logging.getLogger(__name__)

VENDOR_DIR = "vendor/dpa"
MAX_FILES = 12
MAX_TOTAL_CHARS = 200_000
TEXT_EXTS = {".py", ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".sql", ".ts", ".tsx", ".js",
             ".jsx", ".css", ".html", ".sh", ".ipynb"}
_TEXT_NAMES = {"README", "Dockerfile", "Makefile", "requirements.txt"}
_READ = re.compile(r"dpa_read (\{.*?\}) -> (.*)$")


def _repo_name(repo: str) -> str:
    """'social_listening', 'dpa/social_listening' or a bitbucket URL -> 'social_listening' (for folder names only;
    the connector decides what is visible)."""
    r = re.sub(r"\.git$", "", (repo or "").strip().rstrip("/"))
    return r.split("/")[-1].lower()


def _clean(path: str) -> str | None:
    p = (path or "").replace("\\", "/").strip().lstrip("/")
    parts = [s for s in p.split("/") if s and s != "."]
    if not parts or any(s == ".." for s in parts):
        return None
    return "/".join(parts)


def _is_text(path: str) -> bool:
    pp = PurePosixPath(path)
    return pp.suffix.lower() in TEXT_EXTS or pp.name in _TEXT_NAMES


def _field(args: str, key: str) -> str:
    m = re.search(rf'"{key}": "([^"]*)"', args)
    return m.group(1) if m else ""


def pick_files(survey: dict[str, Any] | None, runs: list[Any] | None = None) -> list[dict[str, str]]:
    """The DPA files to copy into the build: {"repo", "branch", "path"}. Paths the survey synthesis named in
    dpa_assets come first; when it named none, the files the survey agents read successfully with dpa_read (most
    read first). Text/code files only, at most MAX_FILES."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(repo: str, branch: str, path: str) -> None:
        name, p = _repo_name(repo), _clean(path)
        if not name or not p or not _is_text(p) or (name, p) in seen or len(out) >= MAX_FILES:
            return
        seen.add((name, p))
        out.append({"repo": name, "branch": (branch or "").strip(), "path": p})

    for a in (survey or {}).get("dpa_assets") or []:
        if isinstance(a, dict) and a.get("repo"):
            for path in a.get("paths") or []:
                if isinstance(path, str):
                    add(str(a["repo"]), str(a.get("branch") or ""), path)
    if out:
        return out
    if not (survey or {}).get("dpa_assets"):
        return []  # the survey didn't pick any DPA code: don't copy what agents merely glanced at
    for f in agent_reads(runs):
        add(f["repo"], f["branch"], f["path"])
    return out


def agent_reads(runs: list[Any] | None) -> list[dict[str, str]]:
    """DPA files the survey agents read successfully with dpa_read (from their trails), most-read first."""
    reads: Counter[tuple[str, str, str]] = Counter()
    for r in runs or []:
        stage = getattr(r, "stage", None) or (r.get("stage") if isinstance(r, dict) else None)
        if str(getattr(stage, "value", stage)) != "survey":
            continue
        trail = getattr(r, "trail", None) if not isinstance(r, dict) else r.get("trail")
        for entry in trail or []:
            m = _READ.search(entry)
            if not m or m.group(2).startswith("error"):
                continue
            args = m.group(1)
            repo, path = _field(args, "repo"), _field(args, "path")
            if repo and path:
                reads[(repo, _field(args, "branch"), path)] += 1
    return [{"repo": repo, "branch": branch, "path": path} for (repo, branch, path), _n in reads.most_common()]


def plan_note(files: list[dict[str, str]]) -> str:
    """The planner's section about the DPA code that will be in the workspace ('' when there is none)."""
    if not files:
        return ""
    repos = sorted({f["repo"] for f in files})
    lines = "\n".join(f"- {VENDOR_DIR}/{f['repo']}/{f['path']}  (DPA repo {f['repo']}"
                      + (f", branch {f['branch']}" if f.get("branch") else "") + ")" for f in files)
    return (
        "## DPA code in the workspace (read-only reference)\n"
        f"These files from DPA's own repositories will be copied into the workspace under {VENDOR_DIR}/<repo>/<path> "
        "before the build starts, so every coding agent can read them with read_file:\n"
        f"{lines}\n"
        "They ARE available to the build: don't plan around DPA code being unavailable and don't re-invent what it "
        "already does. Plan at least one task that adapts them into the POC: copy the needed functions into app/ "
        "modules, fitted to the POC's data and without heavy dependencies the POC doesn't need (e.g. real sentiment "
        "and theme extraction over the posts using the DPA helpers, instead of labels stamped in by a data "
        "generator). Name the vendor/dpa files to read in that task's description, and have the README credit DPA's "
        f"{', '.join(repos)} repositor{'y' if len(repos) == 1 else 'ies'}. "
        f"Never list files under {VENDOR_DIR}/ in a task: that folder is read-only.\n\n"
    )


def _connectors(orch: "Orchestrator") -> list[Any]:
    from .connectors import Connector

    return [c for c in getattr(orch, "connectors", []) or [] if type(c).read_file is not Connector.read_file]


async def fetch(orch: "Orchestrator", p: "Project", ws: "Workspace") -> str | None:
    """Copy the plan's DPA files into vendor/dpa (skipping ones already there) and mark the folder read-only.
    Returns the chat line to post, or None when nothing new was copied."""
    files = (p.plan or {}).get("dpa_files") or []
    if not files:
        return None
    ws.protected[VENDOR_DIR + "/"] = "dpa"  # nobody's task id: a reference copy, adapted into app/, never edited
    conns = _connectors(orch)
    if not conns:
        return None
    root = ws.root / VENDOR_DIR
    total = sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) if root.exists() else 0
    copied: list[tuple[str, str]] = []  # (repo, branch actually read)
    failed = 0
    for f in files[:MAX_FILES]:
        repo, path = _repo_name(str(f.get("repo", ""))), _clean(str(f.get("path", "")))
        if not repo or not path or not _is_text(path):
            continue
        try:
            dest = ws.resolve(f"{VENDOR_DIR}/{repo}/{path}")
        except PermissionError:
            continue
        if dest.exists():
            continue
        out = None
        for c in conns:
            try:
                out = await c.read_file(repo, path, branch=f.get("branch") or None)
            except Exception as e:  # not on the allowlist, a directory, Bitbucket down: skip this file
                log.info("dpa reuse: %s/%s not copied: %s", repo, path, e)
                out = None
            if out:
                break
        content = (out or {}).get("content")
        if not isinstance(content, str) or (out or {}).get("truncated"):
            failed += 1  # a cut-off source file would only mislead the coders
            continue
        if total + len(content) > MAX_TOTAL_CHARS:
            failed += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        total += len(content)
        copied.append((repo, str(out.get("branch") or f.get("branch") or "")))
    if not copied:
        return None
    _write_index(ws, files)
    by_repo: dict[tuple[str, str], int] = Counter(copied)
    where = ", ".join(f"{repo} ({branch})" if branch else repo for (repo, branch) in by_repo)
    return (f"Copied {len(copied)} file{'s' if len(copied) != 1 else ''} from DPA's {where} into {VENDOR_DIR} "
            "for reuse." + (f" {failed} could not be copied." if failed else ""))


def _write_index(ws: "Workspace", files: list[dict[str, str]]) -> None:
    rows = "\n".join(f"- `{f['repo']}/{f['path']}`" + (f" (branch `{f['branch']}`)" if f.get("branch") else "")
                     for f in files if (ws.root / VENDOR_DIR / f["repo"] / f["path"]).exists())
    (ws.root / VENDOR_DIR / "README.md").write_text(
        "# DPA code (read-only reference)\n\n"
        "Copied by PoC Studio from DPA's Bitbucket repositories because the survey picked it for reuse. Adapt what "
        "the POC needs into `app/` (these copies are read-only for the build).\n\n" + rows + "\n",
        encoding="utf-8")
