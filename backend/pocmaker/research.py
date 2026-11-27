"""Research + security tools used by survey agents: DPA connector, GitHub, npm, PyPI, OSV vulnerability DB."""

from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from typing import Any
from urllib.parse import quote

import httpx

from .agents import S, Tool, obj
from .connectors import Connector

UA = {"User-Agent": "pocmaker-survey"}


@lru_cache
def _github_token() -> str | None:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    for exe in ("gh", "gh.exe"):  # reuse the local gh login when present (raises search rate limits)
        try:
            out = subprocess.run([exe, "auth", "token"], capture_output=True, text=True, timeout=5)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except Exception:
            continue
    return None


def _gh_headers() -> dict[str, str]:
    h = {**UA, "Accept": "application/vnd.github+json"}
    tok = _github_token()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


async def github_search(query: str, limit: int = 6) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://api.github.com/search/repositories",
                        params={"q": query, "sort": "stars", "per_page": limit}, headers=_gh_headers())
        r.raise_for_status()
        return [
            {"name": it["full_name"], "url": it["html_url"], "description": (it.get("description") or "")[:200],
             "stars": it["stargazers_count"], "language": it.get("language"),
             "license": (it.get("license") or {}).get("spdx_id"), "updated": it.get("pushed_at", "")[:10],
             "archived": it.get("archived", False), "topics": it.get("topics", [])[:6]}
            for it in r.json().get("items", [])
        ]


async def github_repo(full_name: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"https://api.github.com/repos/{full_name}", headers=_gh_headers())
        r.raise_for_status()
        it = r.json()
        readme = ""
        rr = await c.get(f"https://api.github.com/repos/{full_name}/readme",
                         headers={**_gh_headers(), "Accept": "application/vnd.github.raw"})
        if rr.status_code == 200:
            readme = rr.text[:3000]
        return {"name": it["full_name"], "url": it["html_url"], "description": it.get("description"),
                "stars": it["stargazers_count"], "forks": it["forks_count"], "open_issues": it["open_issues_count"],
                "license": (it.get("license") or {}).get("spdx_id"), "archived": it["archived"],
                "pushed_at": it["pushed_at"], "language": it.get("language"), "readme": readme}


async def npm_search(query: str, limit: int = 6) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://registry.npmjs.org/-/v1/search", params={"text": query, "size": limit}, headers=UA)
        r.raise_for_status()
        out = []
        for o in r.json().get("objects", []):
            pk = o["package"]
            out.append({"name": pk["name"], "version": pk.get("version"), "description": (pk.get("description") or "")[:200],
                        "url": (pk.get("links") or {}).get("npm"), "date": (pk.get("date") or "")[:10],
                        "weekly_downloads": (o.get("downloads") or {}).get("weekly"),
                        "score": round((o.get("score") or {}).get("final", 0), 3)})
        return out


async def npm_info(name: str) -> dict[str, Any]:
    """npm registry facts for vetting one package: license, latest version, last publish, maintainers, weekly
    downloads, deprecation, install scripts (box1 live run: without this the security agents asked the user to paste
    npm metadata)."""
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"https://registry.npmjs.org/{quote(name, safe='@')}", headers=UA)
        if r.status_code == 404:
            return {"name": name, "exists": False}
        r.raise_for_status()
        d = r.json()
        latest = (d.get("dist-tags") or {}).get("latest", "")
        meta = (d.get("versions") or {}).get(latest, {})
        times = d.get("time") or {}
        downloads = None
        try:
            dl = await c.get(f"https://api.npmjs.org/downloads/point/last-week/{quote(name, safe='@')}", headers=UA)
            downloads = dl.json().get("downloads") if dl.status_code == 200 else None
        except httpx.HTTPError:
            pass
        scripts = meta.get("scripts") or {}
        return {"name": name, "exists": True, "latest": latest, "license": meta.get("license") or d.get("license"),
                "published_latest": (times.get(latest) or "")[:10], "modified": (times.get("modified") or "")[:10],
                "created": (times.get("created") or "")[:10], "weekly_downloads": downloads,
                "maintainers": len(d.get("maintainers") or []), "deprecated": meta.get("deprecated") or None,
                "install_scripts": {k: v[:120] for k, v in scripts.items() if k in ("preinstall", "install", "postinstall")},
                "repository": ((meta.get("repository") or {}) if isinstance(meta.get("repository"), dict)
                               else {"url": meta.get("repository")}).get("url"),
                "description": (meta.get("description") or "")[:200]}


async def pypi_info(name: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"https://pypi.org/pypi/{name}/json", headers=UA)
        if r.status_code == 404:
            return {"name": name, "exists": False}
        r.raise_for_status()
        info = r.json()["info"]
        return {"name": name, "exists": True, "version": info.get("version"), "summary": info.get("summary"),
                "license": info.get("license_expression") or (info.get("license") or "")[:60],
                "home": info.get("home_page") or (info.get("project_urls") or {}).get("Homepage"),
                "requires_python": info.get("requires_python")}


async def osv_vulns(name: str, ecosystem: str, version: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"package": {"name": name, "ecosystem": ecosystem}}
    if version:
        body["version"] = version
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post("https://api.osv.dev/v1/query", json=body, headers=UA)
        r.raise_for_status()
        vulns = r.json().get("vulns", [])
        return {"package": name, "ecosystem": ecosystem, "version": version, "count": len(vulns),
                "ids": [v["id"] for v in vulns[:10]],
                "summaries": [(v.get("summary") or "")[:120] for v in vulns[:5]]}


def dpa_repo_tools(connectors: list[Connector]) -> list[Tool]:
    """Look inside DPA's repositories (any branch). Only connectors that support it answer; a repo outside the
    connector's allowlist is refused by the connector itself."""

    async def ask(method: str, a: dict[str, Any], *args: Any) -> Any:
        errors = []
        for c in connectors:
            try:
                out = await getattr(c, method)(a.get("repo", ""), *args, branch=a.get("branch") or None)
            except Exception as e:  # NotVisible / BitbucketError: tell the agent, don't fail the round
                errors.append(str(e))
                continue
            if out is not None:
                return out
        return "error: " + ("; ".join(errors) if errors else "no DPA repository connector is configured")

    branch = {"type": "string", "description": "optional; default: the main branch, or the newest branch with code"}
    return [
        Tool("dpa_repo", "One DPA repository: description, language, all branches (newest first), files at the root and "
             "the README. repo: the name from search_dpa (e.g. 'healthcare_poc').",
             {"type": "object", "properties": {"repo": S, "branch": branch}, "required": ["repo"]},
             lambda a: ask("details", a)),
        Tool("dpa_list", "List a directory in a DPA repository (path relative to the repo root; '' = root).",
             {"type": "object", "properties": {"repo": S, "path": S, "branch": branch}, "required": ["repo"]},
             lambda a: ask("list_dir", a, a.get("path", ""))),
        Tool("dpa_read", "Read one file from a DPA repository (first 40,000 characters).",
             {"type": "object", "properties": {"repo": S, "path": S, "branch": branch}, "required": ["repo", "path"]},
             lambda a: ask("read_file", a, a.get("path", ""))),
    ]


def research_tools(connectors: list[Connector], github: bool = False) -> list[Tool]:
    async def dpa(a: dict[str, Any]) -> Any:
        out = []
        for c in connectors:
            out += [x.model_dump() for x in await c.search(a.get("query", ""), limit=6)]
        return out or "no internal assets matched"

    repo_tools = dpa_repo_tools(connectors) if any(type(c).details is not Connector.details for c in connectors) else []

    gh = [
        Tool("search_github", "Search GitHub repositories (open-source apps/libraries close to the idea). "
             "Supports GitHub qualifiers, e.g. 'invoice ocr language:python stars:>50'.",
             obj({"query": S}), lambda a: github_search(a.get("query", ""))),
        Tool("github_repo", "Details + README excerpt for one GitHub repo, by 'owner/name'.",
             obj({"full_name": S}), lambda a: github_repo(a.get("full_name", ""))),
    ]
    return [
        Tool("search_dpa", "Search DPA's internal AI platform and repositories for reusable assets.",
             obj({"query": S}), dpa),
        *repo_tools,
        *(gh if github else []),
        Tool("search_npm", "Search npm for frontend/JS components and libraries.",
             obj({"query": S}), lambda a: npm_search(a.get("query", ""))),
        Tool("pypi_info", "Look up a Python package on PyPI by exact name.",
             obj({"name": S}), lambda a: pypi_info(a.get("name", ""))),
    ]


def security_tools(github: bool = False) -> list[Tool]:
    gh = [Tool("github_repo", "Repo metadata (license, archived, stars, last push, README) by 'owner/name'.",
               obj({"full_name": S}), lambda a: github_repo(a.get("full_name", "")))]
    return [
        *(gh if github else []),
        Tool("osv_vulns", "Known vulnerabilities from the OSV database. ecosystem: npm | PyPI | Go | crates.io.",
             {"type": "object", "properties": {"name": S, "ecosystem": S, "version": S}, "required": ["name", "ecosystem"]},
             lambda a: osv_vulns(a.get("name", ""), a.get("ecosystem", "npm"), a.get("version") or None)),
        Tool("pypi_info", "PyPI metadata by exact package name.", obj({"name": S}), lambda a: pypi_info(a.get("name", ""))),
        Tool("npm_info", "npm registry metadata by exact package name: license, latest version and publish date, "
             "weekly downloads, maintainers, deprecation, install scripts, repository.",
             obj({"name": S}), lambda a: npm_info(a.get("name", ""))),
    ]
