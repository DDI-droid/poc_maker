"""Connectors to internal asset sources (DPA AI platform, repositories, ...).

`Connector` is the interface the survey stage uses. `DummyDPAConnector` returns a small canned catalog so the
pipeline runs end to end; replace it with real connectors (Git server, model registry, data catalog) by adding a
class and listing it in `get_connectors()`.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Literal

from pydantic import BaseModel, Field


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


def get_connectors() -> list[Connector]:
    return [DummyDPAConnector()]
