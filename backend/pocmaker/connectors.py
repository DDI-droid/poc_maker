"""Connectors to internal asset sources (DPA AI platform, repositories, ...).

`Connector` is the interface the survey stage uses. `BitbucketConnector` reads DPA's Bitbucket workspace, limited to an
allowlist of repos (all branches); `DummyDPAConnector` returns a small canned catalog when no workspace is configured.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)


class Asset(BaseModel):
    id: str
    source: str
    kind: Literal["repo", "component", "model", "dataset", "api", "template"]
    name: str
    description: str
    url: str = ""
    tags: list[str] = Field(default_factory=list)
    license: str = "internal"
    score: float = 0.0


class Connector(ABC):
    name: str = "connector"

    @abstractmethod
    async def search(self, query: str, limit: int = 8) -> list[Asset]: ...

    @abstractmethod
    async def get(self, asset_id: str) -> Asset | None: ...

    # Repository-backed connectors also let agents look inside an asset. None = not supported by this connector.
    async def details(self, repo: str, branch: str | None = None) -> dict[str, Any] | None:
        return None

    async def list_dir(self, repo: str, path: str = "", branch: str | None = None) -> dict[str, Any] | None:
        return None

    async def read_file(self, repo: str, path: str, branch: str | None = None) -> dict[str, Any] | None:
        return None

    def describe(self) -> dict[str, Any]:
        return {"name": self.name}


_CATALOG = [
    ("dpa-rag-starter", "template", "RAG starter (FastAPI + hybrid BM25/vector retrieval + citations)",
     ["rag", "retrieval", "search", "documents", "chat", "bm25", "llm", "qa"]),
    ("dpa-streamlit-shell", "template", "Streamlit app shell with auth stub, sidebar nav and theming",
     ["streamlit", "dashboard", "ui", "frontend", "demo"]),
    ("dpa-react-dash", "template", "React + Vite dashboard kit (charts, tables, filters, dark mode)",
     ["react", "dashboard", "charts", "ui", "frontend", "analytics"]),
    ("dpa-doc-extract", "component", "Document extraction service: PDF/DOCX/scans -> structured JSON (OCR, tables)",
     ["pdf", "ocr", "extraction", "documents", "tables", "invoice", "parsing"]),
    ("dpa-fin-data-api", "api", "Financial market data API wrapper (prices, fundamentals, filings) with caching",
     ["finance", "market", "stocks", "fundamentals", "filings", "data"]),
    ("dpa-news-sentiment", "model", "News sentiment + entity tagging model (finance-tuned)",
     ["nlp", "sentiment", "news", "entities", "finance", "classification"]),
    ("dpa-forecast-kit", "component", "Time-series forecasting toolkit (Prophet/ARIMA/LightGBM) with backtests",
     ["forecast", "time-series", "prediction", "ml", "demand"]),
    ("dpa-agent-runtime", "component", "Tool-calling agent runtime with memory, tracing and guardrails",
     ["agent", "llm", "tools", "automation", "chatbot", "workflow"]),
    ("dpa-esg-dataset", "dataset", "Curated ESG scores and disclosures dataset (company-level, yearly)",
     ["esg", "sustainability", "dataset", "finance", "scores"]),
    ("dpa-kyc-pipeline", "repo", "KYC/AML screening pipeline: entity resolution, sanctions lists, risk scoring",
     ["kyc", "aml", "compliance", "screening", "risk", "entity"]),
    ("dpa-chart-narrator", "component", "Turns charts/tables into narrative commentary with an LLM",
     ["charts", "narrative", "report", "llm", "commentary", "summary"]),
    ("dpa-auth-gateway", "component", "Drop-in auth gateway (OIDC/SSO, API keys) for internal demos",
     ["auth", "sso", "login", "security", "gateway"]),
]


class DummyDPAConnector(Connector):
    name = "dpa-ai (dummy)"

    def __init__(self) -> None:
        self.assets = [
            Asset(id=i, source=self.name, kind=k, name=i, description=d, tags=t, url=f"dpa://repos/{i}")
            for i, k, d, t in _CATALOG
        ]

    async def search(self, query: str, limit: int = 8) -> list[Asset]:
        words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2}
        scored = []
        for a in self.assets:
            hay = set(a.tags) | set(re.findall(r"[a-z0-9]+", a.description.lower()))
            hits = len(words & hay)
            if hits:
                scored.append(a.model_copy(update={"score": round(hits / max(len(words), 1), 3)}))
        return sorted(scored, key=lambda a: a.score, reverse=True)[:limit]

    async def get(self, asset_id: str) -> Asset | None:
        return next((a for a in self.assets if a.id == asset_id), None)


class NotVisible(Exception):
    """A repo outside the allowlist, or a path that tries to leave the repo."""


class BitbucketError(Exception):
    pass


API = "https://api.bitbucket.org/2.0"
README_NAMES = ("README.md", "readme.md", "Readme.md", "README.rst", "README.txt", "README")
MAX_FILE_CHARS = 40_000
MAX_README_CHARS = 6_000
MAX_LISTING = 200
CACHE_TTL_S = 600


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2}


class BitbucketConnector(Connector):
    """DPA's Bitbucket Cloud workspace, read-only, limited to `repos` (every branch of each).

    The allowlist is enforced here, before any request: whatever the token can read, agents only ever see these
    repos. Branch names are resolved to commit hashes (names like feature/x would be ambiguous in /src URLs). Repos
    whose main branch is empty (e.g. only a .gitignore, code on a feature branch) default to the most recently
    updated branch that has code."""

    def __init__(self, workspace: str, repos: list[str], auth: dict[str, str],
                 client: httpx.AsyncClient | None = None) -> None:
        self.workspace = workspace.strip()
        self.repos = [r.strip().lower() for r in repos if r.strip()]
        self.name = f"dpa-bitbucket ({self.workspace})"
        self._headers = {"Accept": "application/json", "User-Agent": "pocmaker-dpa-connector", **auth}
        self._client = client
        self._cache: dict[str, tuple[float, Any]] = {}

    # ---------- construction ----------

    @staticmethod
    def auth_from_env() -> dict[str, str] | None:
        if tok := os.environ.get("BITBUCKET_ACCESS_TOKEN"):
            return {"Authorization": f"Bearer {tok}"}
        email, tok = os.environ.get("BITBUCKET_EMAIL"), os.environ.get("BITBUCKET_API_TOKEN")
        if email and tok:
            return {"Authorization": "Basic " + base64.b64encode(f"{email}:{tok}".encode()).decode()}
        if tok:  # Atlassian: Bearer authentication works for API tokens without the account email
            return {"Authorization": f"Bearer {tok}"}
        return None

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "kind": "bitbucket", "workspace": self.workspace, "visible_repos": self.repos}

    # ---------- allowlist and paths ----------

    def slug(self, repo: str) -> str:
        """Accepts 'slug', 'workspace/slug', 'bitbucket:workspace/slug' or a bitbucket.org URL; the repo must be on
        the allowlist (and in this workspace)."""
        r = (repo or "").strip().rstrip("/")
        r = re.sub(r"^bitbucket:", "", r)
        r = re.sub(r"^https?://(www\.)?bitbucket\.org/", "", r)
        r = re.sub(r"\.git$", "", r)
        parts = [x for x in r.split("/") if x]
        if len(parts) >= 2:
            if parts[0].lower() != self.workspace.lower():
                raise NotVisible(f"'{repo}' is not visible (only {', '.join(self.repos)} in {self.workspace})")
            parts = parts[1:2]
        s = parts[0].lower() if parts else ""
        if s not in self.repos:
            raise NotVisible(f"'{repo}' is not visible (only {', '.join(self.repos)} in {self.workspace})")
        return s

    @staticmethod
    def clean_path(path: str) -> str:
        p = (path or "").replace("\\", "/").strip().lstrip("/")
        if any(seg == ".." for seg in p.split("/")):
            raise NotVisible("paths must stay inside the repo")
        return "/".join(quote(seg, safe="") for seg in p.split("/") if seg and seg != ".")

    # ---------- HTTP ----------

    async def _request(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        client = self._client or httpx.AsyncClient(timeout=20, follow_redirects=True)
        try:
            r = await client.get(url, params=params, headers=self._headers)
        except httpx.HTTPError as e:
            raise BitbucketError(f"Bitbucket unreachable: {type(e).__name__}") from e
        finally:
            if self._client is None:
                await client.aclose()
        if r.status_code in (401, 403):
            raise BitbucketError(f"Bitbucket refused the request (HTTP {r.status_code}): check the token and that it "
                                 "can read this repo (scope read:repository)")
        if r.status_code == 404:
            raise BitbucketError("not found on Bitbucket")
        if r.status_code >= 400:
            raise BitbucketError(f"Bitbucket HTTP {r.status_code}")
        return r

    async def _json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return (await self._request(f"{API}{path}", params)).json()

    async def _cached(self, key: str, make) -> Any:
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL_S:
            return hit[1]
        val = await make()
        self._cache[key] = (time.time(), val)
        return val

    def _repo_path(self, slug: str) -> str:
        return f"/repositories/{quote(self.workspace, safe='')}/{quote(slug, safe='')}"

    async def _branches(self, slug: str) -> list[dict[str, Any]]:
        async def make():
            out, url, params = [], f"{API}{self._repo_path(slug)}/refs/branches", {"pagelen": 100, "sort": "-target.date"}
            while url and len(out) < 500:
                data = (await self._request(url, params)).json()
                out += [{"name": b["name"], "hash": (b.get("target") or {}).get("hash", ""),
                         "date": (b.get("target") or {}).get("date", ""),
                         "message": ((b.get("target") or {}).get("message") or "").strip().split("\n")[0][:100]}
                        for b in data.get("values", [])]
                url, params = data.get("next"), None
            return sorted(out, key=lambda b: b["date"], reverse=True)
        return await self._cached(f"branches:{slug}", make)

    async def _listing(self, slug: str, commit: str, path: str = "") -> list[dict[str, Any]]:
        async def make():
            out, url = [], f"{API}{self._repo_path(slug)}/src/{commit}/{path + '/' if path else ''}"
            params: dict[str, Any] | None = {"pagelen": 100}
            while url and len(out) < MAX_LISTING:
                r = await self._request(url, params)
                data = r.json()
                if not isinstance(data, dict) or "values" not in data:
                    raise BitbucketError("that path is a file, not a directory")
                out += [{"path": v.get("path", ""), "type": "dir" if v.get("type") == "commit_directory" else "file",
                         **({"size": v["size"]} if "size" in v else {})} for v in data["values"]]
                url, params = data.get("next"), None
            return out[:MAX_LISTING]
        return await self._cached(f"ls:{slug}:{commit}:{path}", make)

    async def _commit(self, slug: str, branch: str | None) -> tuple[str, str]:
        """(branch name, commit hash): the requested branch, else the default branch, or the newest branch with
        code when the default branch is (nearly) empty."""
        branches = await self._branches(slug)
        if not branches:
            raise BitbucketError("the repo has no branches")
        if branch:
            b = next((x for x in branches if x["name"] == branch), None)
            if not b:
                raise BitbucketError(f"no branch '{branch}'; branches: {', '.join(x['name'] for x in branches[:30])}")
            return b["name"], b["hash"]
        meta = await self._meta(slug)
        main = next((x for x in branches if x["name"] == meta.get("mainbranch")), None)
        candidates = ([main] if main else []) + [b for b in branches if b is not main][:6]
        for b in candidates:
            files = [e for e in await self._listing(slug, b["hash"]) if e["path"] not in (".gitignore", ".gitattributes")]
            if len(files) >= 2:
                return b["name"], b["hash"]
        b = main or branches[0]
        return b["name"], b["hash"]

    async def _meta(self, slug: str) -> dict[str, Any]:
        async def make():
            d = await self._json(self._repo_path(slug))
            return {"name": d.get("name") or slug, "description": (d.get("description") or "").strip(),
                    "language": d.get("language") or "", "updated_on": d.get("updated_on") or "",
                    "mainbranch": (d.get("mainbranch") or {}).get("name") or "",
                    "url": ((d.get("links") or {}).get("html") or {}).get("href")
                    or f"https://bitbucket.org/{self.workspace}/{slug}"}
        return await self._cached(f"meta:{slug}", make)

    async def _readme(self, slug: str, commit: str, listing: list[dict[str, Any]]) -> str:
        names = {e["path"] for e in listing if e["type"] == "file"}
        for n in README_NAMES:
            if n in names:
                r = await self._request(f"{API}{self._repo_path(slug)}/src/{commit}/{quote(n)}")
                return r.text[:MAX_README_CHARS]
        return ""

    # ---------- Connector API ----------

    async def details(self, repo: str, branch: str | None = None) -> dict[str, Any]:
        s = self.slug(repo)
        meta = await self._meta(s)
        name, commit = await self._commit(s, branch)
        listing = await self._listing(s, commit)
        branches = await self._branches(s)
        return {"id": f"bitbucket:{self.workspace}/{s}", **meta,
                "branch": name, "commit": commit[:12],
                "branches": [{k: b[k] for k in ("name", "date", "message")} for b in branches[:25]],
                "files": [e["path"] + ("/" if e["type"] == "dir" else "") for e in listing],
                "readme": await self._readme(s, commit, listing)}

    async def list_dir(self, repo: str, path: str = "", branch: str | None = None) -> dict[str, Any]:
        s = self.slug(repo)
        p = self.clean_path(path)
        name, commit = await self._commit(s, branch)
        return {"repo": s, "branch": name, "path": p or "/", "entries": await self._listing(s, commit, p)}

    async def read_file(self, repo: str, path: str, branch: str | None = None) -> dict[str, Any]:
        s = self.slug(repo)
        p = self.clean_path(path)
        if not p:
            raise NotVisible("give a file path")
        name, commit = await self._commit(s, branch)
        r = await self._request(f"{API}{self._repo_path(s)}/src/{commit}/{p}")
        if "application/json" in r.headers.get("content-type", ""):
            try:
                data = r.json()
            except ValueError:
                data = None
            if isinstance(data, dict) and "values" in data and "pagelen" in data:
                raise BitbucketError("that path is a directory: use the listing tool")
        text = r.text
        return {"repo": s, "branch": name, "path": p, "truncated": len(text) > MAX_FILE_CHARS,
                "content": text[:MAX_FILE_CHARS]}

    async def search(self, query: str, limit: int = 8) -> list[Asset]:
        words = _words(query)
        out = []
        for s in self.repos:
            try:
                d = await self.details(s)
            except (BitbucketError, NotVisible) as e:
                log.warning("bitbucket connector: %s: %s", s, e)
                continue
            hay = _words(" ".join([s.replace("_", " ").replace("-", " "), d["name"], d["description"], d["language"],
                                   d["readme"], " ".join(b["name"] for b in d["branches"])]))
            hits = len(words & hay)
            if hits:
                first = next((l.strip("# ").strip() for l in d["readme"].splitlines() if l.strip("# ").strip()), "")
                out.append(Asset(id=d["id"], source=self.name, kind="repo", name=s,
                                 description=(d["description"] or first or s)[:300], url=d["url"],
                                 tags=[t for t in [d["language"], f"branch:{d['branch']}"] if t],
                                 score=round(hits / max(len(words), 1), 3)))
        return sorted(out, key=lambda a: a.score, reverse=True)[:limit]

    async def get(self, asset_id: str) -> Asset | None:
        try:
            d = await self.details(asset_id)
        except (BitbucketError, NotVisible):
            return None
        return Asset(id=d["id"], source=self.name, kind="repo", name=d["name"], description=d["description"],
                     url=d["url"], tags=[d["language"]] if d["language"] else [])


def get_connectors() -> list[Connector]:
    from .config import get_settings

    s = get_settings()
    if s.bitbucket_workspace:
        auth = BitbucketConnector.auth_from_env()
        if auth is None:
            # No silent fallback to the dummy catalog: a demo must not show invented "internal" assets.
            log.warning("POCMAKER_BITBUCKET_WORKSPACE is set but no Bitbucket credentials (BITBUCKET_ACCESS_TOKEN, or "
                        "BITBUCKET_EMAIL + BITBUCKET_API_TOKEN): no DPA connector")
            return []
        return [BitbucketConnector(s.bitbucket_workspace, s.bitbucket_repos.split(","), auth)]
    return [DummyDPAConnector()]
