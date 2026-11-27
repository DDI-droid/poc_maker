"""Publish each POC to DPA's Bitbucket: a repo per POC, `main` for the first live build, a branch + pull request per change.

- First time a POC goes live: create a new private repo `poc-<name>-<id>` and push the code to `main` (optionally in a
  shared project, POCMAKER_BITBUCKET_PROJECT, or a new project per POC, POCMAKER_BITBUCKET_PROJECT_PER_POC).
- After each live change: commit to a branch `change/<n>-<title>`, push it, open a pull request into `main`, and ask in
  chat whether to merge it ("Merge into main" merges the PR through the API; it can also be merged in Bitbucket).

The git history lives in the project folder (`repo.git`) with the POC workspace as its working tree, out of the coding
agents' reach (the sandbox only exposes the workspace). Committed: the POC's code, tests and docs; never dependencies,
builds, databases, logs or the user's uploaded inputs (`data/uploads`, which may hold client data). Credentials come
from the environment (BITBUCKET_API_TOKEN + BITBUCKET_EMAIL, or BITBUCKET_ACCESS_TOKEN) and are sent as an HTTP header
on each push: never in a URL, a remote or a git config. Off unless POCMAKER_BITBUCKET_PUSH=true.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from .connectors import API, BitbucketConnector
from .domain import Project, Question

if TYPE_CHECKING:
    from .orchestrator import Orchestrator

log = logging.getLogger(__name__)

EXCLUDE = ["node_modules/", ".venv/", "venv/", "dist/", "build/", "__pycache__/", "*.pyc", ".pytest_cache/", "pydeps/",
           "*.db", "*.db-journal", "*.db-wal", "*.db-shm", "*.sqlite", "*.sqlite3", "*.log", ".smoke.log",
           "data/uploads/", ".env", ".env.*", "frontend/node_modules/", "frontend/dist/"]
AUTHOR = ["-c", "user.name=PoC Studio", "-c", "user.email=pocmaker@noreply.invalid"]


def _settings():
    from .config import get_settings

    return get_settings()


def enabled() -> bool:
    s = _settings()
    return bool(s.bitbucket_push and (s.bitbucket_push_workspace or s.bitbucket_workspace)
                and BitbucketConnector.auth_from_env() and _git_auth())


def _git_auth() -> str | None:
    """Basic-auth header value for git over HTTPS (Atlassian: API tokens use the static username
    x-bitbucket-api-token-auth; repository/workspace access tokens use x-token-auth)."""
    if tok := os.environ.get("BITBUCKET_API_TOKEN"):
        user = "x-bitbucket-api-token-auth"
    elif tok := os.environ.get("BITBUCKET_ACCESS_TOKEN"):
        user = "x-token-auth"
    else:
        return None
    return "Basic " + base64.b64encode(f"{user}:{tok}".encode()).decode()


def slugify(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:n].strip("-") or "poc"


class Publisher:
    def __init__(self, orch: "Orchestrator", p: Project, client: httpx.AsyncClient | None = None) -> None:
        s = _settings()
        self.orch, self.p = orch, p
        self.workspace = s.bitbucket_push_workspace or s.bitbucket_workspace or ""
        self.project_key = s.bitbucket_project
        self.work_tree = orch.store.workspace(p.id)
        self.git_dir = orch.store.dir(p.id) / "repo.git"
        self._client = client
        self._headers = {"Accept": "application/json", **(BitbucketConnector.auth_from_env() or {})}

    # ---------- git ----------

    def remote_url(self, slug: str) -> str:
        return f"https://bitbucket.org/{self.workspace}/{slug}.git"

    def git(self, *args: str, auth: bool = False, check: bool = True) -> str:
        cmd = ["git", f"--git-dir={self.git_dir}", f"--work-tree={self.work_tree}", *AUTHOR]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        if auth and (header := _git_auth()):
            env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                        "GIT_CONFIG_VALUE_0": f"Authorization: {header}"})
        try:
            r = subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=300, env=env)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"git {args[0]} timed out after 5 minutes (network?)") from None
        if check and r.returncode != 0:
            # Never echo the command line (it may carry the auth header): only git's own message.
            raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[-400:]}")
        return r.stdout.strip()

    def _ensure_repo(self) -> None:
        if not (self.git_dir / "HEAD").exists():
            subprocess.run(["git", "init", "-q", "--bare", str(self.git_dir)], check=True, capture_output=True)
            subprocess.run(["git", f"--git-dir={self.git_dir}", "config", "core.bare", "false"], check=True)
            self.git("symbolic-ref", "HEAD", "refs/heads/main")
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text("\n".join(EXCLUDE) + "\n", encoding="utf-8")

    def _commit(self, message: str) -> bool:
        self.git("add", "-A", ".")
        if not self.git("status", "--porcelain", check=False):
            return False
        self.git("commit", "-q", "-m", message)
        return True

    # ---------- Bitbucket REST ----------

    async def _api(self, method: str, path: str, json: dict | None = None) -> httpx.Response:
        client = self._client or httpx.AsyncClient(timeout=30)
        try:
            return await client.request(method, f"{API}{path}", json=json, headers=self._headers)
        finally:
            if self._client is None:
                await client.aclose()

    def project_key_for_poc(self) -> str:
        """A Bitbucket project key for this POC: letters/digits, starting with a letter (e.g. PIT2E9A)."""
        initials = "".join(w[0] for w in re.findall(r"[A-Za-z]+", self.p.name)[:4]).upper()
        return ("P" + initials + re.sub(r"[^A-Z0-9]", "", self.p.id.upper())[-4:])[:10]

    async def _create_project(self) -> tuple[str | None, str]:
        """DPA files each POC under its own Bitbucket project ("Yes Bank POC", "americana_poc", ...): create one.
        Returns (key, note); key None when Bitbucket refuses (e.g. the token lacks admin:project:bitbucket)."""
        key = self.project_key_for_poc()
        r = await self._api("POST", f"/workspaces/{self.workspace}/projects", {
            "name": f"{self.p.name} (POC)"[:100], "key": key, "is_private": True,
            "description": ((self.p.brief.one_liner if self.p.brief else "") or self.p.name)[:250]})
        if r.status_code < 400:
            return key, ""
        log.warning("bitbucket project not created: HTTP %s %s", r.status_code, r.text[:200])
        return None, (f"Bitbucket didn't let me create a project for it (HTTP {r.status_code}; the token needs "
                      "admin:project:bitbucket), so the repo is in the workspace's default project.")

    async def _create_repo(self, slug: str, project: str | None) -> str:
        body: dict[str, Any] = {"scm": "git", "is_private": True,
                                "description": ((self.p.brief.one_liner if self.p.brief else "") or self.p.name)[:250]}
        if project:
            body["project"] = {"key": project}
        r = await self._api("POST", f"/repositories/{self.workspace}/{slug}", body)
        if r.status_code == 400 and "already exists" in r.text.lower():
            # Ours from an earlier attempt whose push failed (the slug carries this POC's id): reuse it.
            got = await self._api("GET", f"/repositories/{self.workspace}/{slug}")
            if got.status_code < 400:
                r = got
        if r.status_code >= 400:
            raise RuntimeError(f"Bitbucket refused to create {self.workspace}/{slug} (HTTP {r.status_code}): {r.text[:300]}")
        return ((r.json().get("links") or {}).get("html") or {}).get("href") or f"https://bitbucket.org/{self.workspace}/{slug}"

    async def _open_pr(self, slug: str, branch: str, title: str, description: str) -> dict[str, Any] | None:
        r = await self._api("POST", f"/repositories/{self.workspace}/{slug}/pullrequests", {
            "title": title[:200], "description": description[:4000], "close_source_branch": False,
            "source": {"branch": {"name": branch}}, "destination": {"branch": {"name": "main"}}})
        if r.status_code >= 400:
            log.warning("pull request for %s not opened: HTTP %s %s", branch, r.status_code, r.text[:200])
            return None
        d = r.json()
        return {"id": d.get("id"), "url": ((d.get("links") or {}).get("html") or {}).get("href", "")}

    async def merge_pr(self, slug: str, pr_id: int) -> None:
        r = await self._api("POST", f"/repositories/{self.workspace}/{slug}/pullrequests/{pr_id}/merge",
                            {"merge_strategy": "merge_commit", "close_source_branch": False})
        if r.status_code >= 400:
            raise RuntimeError(f"Bitbucket did not merge PR #{pr_id} (HTTP {r.status_code}): {r.text[:300]}")

    # ---------- the two moments ----------

    async def publish_initial(self) -> dict[str, Any]:
        slug = f"poc-{slugify(self.p.name)}-{self.p.id[-6:]}"
        await asyncio.to_thread(self._ensure_repo)
        # Just a repo by default (Bitbucket files it in the workspace's default project). Optional: a shared project
        # (POCMAKER_BITBUCKET_PROJECT) or a new project per POC (POCMAKER_BITBUCKET_PROJECT_PER_POC, needs workspace admin).
        if self.project_key:
            project, note = self.project_key, ""
        elif _settings().bitbucket_project_per_poc:
            project, note = await self._create_project()
        else:
            project, note = None, ""
        url = await self._create_repo(slug, project)
        await asyncio.to_thread(self._commit, f"PoC Studio: first live build of {self.p.name}")
        await asyncio.to_thread(self.git, "push", "-q", self.remote_url(slug), "HEAD:refs/heads/main", auth=True)
        repo = {"provider": "bitbucket", "workspace": self.workspace, "slug": slug, "url": url, "project": project,
                "changes": 0, "prs": [], "note": note}
        self.p.repo = repo
        return repo

    async def publish_change(self, title: str, summary: str) -> dict[str, Any] | None:
        repo = self.p.repo or {}
        slug = repo["slug"]
        n = int(repo.get("changes", 0)) + 1
        branch = f"change/{n}-{slugify(title, 30)}"
        await asyncio.to_thread(self._ensure_repo)
        # The new branch starts from the last published state; the working tree already holds the change.
        await asyncio.to_thread(self.git, "branch", "-f", branch, "HEAD")
        await asyncio.to_thread(self.git, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        if not await asyncio.to_thread(self._commit, f"PoC Studio: {title}"):
            return None
        await asyncio.to_thread(self.git, "push", "-q", self.remote_url(slug), f"HEAD:refs/heads/{branch}", auth=True)
        pr = await self._open_pr(slug, branch, title, summary)
        repo["changes"] = n
        entry = {"branch": branch, "title": title, **(pr or {})}
        repo.setdefault("prs", []).append(entry)
        self.p.repo = repo
        return entry


async def publish(orch: "Orchestrator", p: Project, title: str = "", summary: str = "") -> None:
    """Called after a successful deploy: the first time creates the repo and pushes main, later ones push a change
    branch with a pull request. Failures are reported in chat and never fail the pipeline."""
    if not enabled():
        return
    pub = Publisher(orch, p)
    try:
        if not p.repo:
            orch.status(p, "Publishing the POC to Bitbucket...")
            repo = await pub.publish_initial()
            where = f" in project `{repo['project']}`" if repo.get("project") else ""
            orch.say(p, f"**Published to Bitbucket**: its own repo [{repo['workspace']}/{repo['slug']}]({repo['url']}){where} "
                        "(branch `main`). Every change from now on goes to its own branch with a pull request."
                        + (f" {repo['note']}" if repo.get("note") else ""), kind="git")
        else:
            orch.status(p, "Pushing this change to its own Bitbucket branch...")
            entry = await pub.publish_change(title or "change", summary)
            if entry is None:
                return
            where = f"[pull request #{entry['id']}]({entry['url']})" if entry.get("id") else "a branch (no pull request)"
            orch.say(p, f"**Pushed this change** to branch `{entry['branch']}` with {where}.", kind="git")
            if entry.get("id"):
                q = Question(asked_by="orchestrator", stage=p.stage, topic="git-merge", blocking=False,
                             text=f"Merge `{entry['branch']}` (PR #{entry['id']}) into main?",
                             options=["Merge into main", "Keep it as a branch"],
                             context=f"pr={entry['id']};branch={entry['branch']}")
                p.questions.append(q)
                orch.bus.publish(p.id, "question", question=q.model_dump())
        orch.save(p)
    except Exception as e:
        log.exception("bitbucket publish failed for %s", p.id)
        orch.say(p, f"I couldn't publish to Bitbucket: {str(e)[:300]}", kind="git", error=True)


async def on_answer(orch: "Orchestrator", p: Project, q: Question) -> None:
    if not (q.answer or "").lower().startswith("merge"):
        orch.say(p, "Kept as a branch. Merge it in Bitbucket, or tell me to merge it later.", kind="git")
        return
    pr_id = int(re.search(r"pr=(\d+)", q.context).group(1))
    branch = re.search(r"branch=([^;]+)", q.context).group(1)
    try:
        await Publisher(orch, p).merge_pr((p.repo or {})["slug"], pr_id)
        for entry in (p.repo or {}).get("prs", []):
            if entry.get("id") == pr_id:
                entry["merged"] = True
        orch.save(p)
        orch.say(p, f"**Merged** `{branch}` (PR #{pr_id}) into main.", kind="git")
    except Exception as e:
        orch.say(p, f"I couldn't merge PR #{pr_id}: {str(e)[:300]}", kind="git", error=True)


def describe() -> dict[str, Any]:
    s = _settings()
    return {"enabled": enabled(), "workspace": s.bitbucket_push_workspace or s.bitbucket_workspace,
            "project": s.bitbucket_project}
