"""LLM call ledger for internal cost audit (not exposed through the API or the UI).

Every model call, successful or not, appends one JSON line to `data/audit/llm_calls.jsonl`. Each line records
who made the call (project, stage, agent, round, step, purpose), what was sent (role, model, reasoning effort,
tools, json mode), what came back (status, HTTP code, error, finish reason, OpenAI response and request ids,
latency) and the token usage split the way OpenAI bills it:

    input_uncached = prompt_tokens - cached_tokens - cache_write_tokens   (standard input rate)
    cache_write    = cache_write_tokens                                     (cache write rate)
    cached         = cached_tokens                                          (cached input rate)
    output         = completion_tokens  (includes reasoning_tokens)         (output rate)

Prices live in `backend/pricing.yaml`. A model's prices are only used once the file is marked verified; until then
calls are logged with tokens and `cost_usd: null`, and `scripts/cost_report.py` can price them later from tokens.

Failed calls: an HTTP error response carries no usage and is recorded with `billing: "not_billed"` and zero cost.
A network error or timeout may or may not have been processed by the provider: it is recorded with
`billing: "unknown"` and an estimate of the prompt tokens, so the report can show the worst-case exposure.

Attribution comes from a context variable that the orchestrator, the stages and the agent runtime fill in
(`cost_scope(...)` / `set_scope(...)`); asyncio tasks inherit it when they are created.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

import yaml

from .config import BACKEND_DIR, get_settings

log = logging.getLogger(__name__)

PRICING_FILE = BACKEND_DIR / "pricing.yaml"
_scope: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar("llm_cost_scope", default={})
_lock = threading.Lock()


# ---------- attribution ----------

def current_scope() -> dict[str, Any]:
    return dict(_scope.get())


def set_scope(**fields: Any) -> None:
    """Update the attribution for the rest of the current task (and tasks it creates afterwards)."""
    _scope.set({**_scope.get(), **fields})


@contextlib.contextmanager
def cost_scope(**fields: Any) -> Iterator[None]:
    """Attribution for the duration of a block."""
    token = _scope.set({**_scope.get(), **fields})
    try:
        yield
    finally:
        _scope.reset(token)


# ---------- pricing ----------

@lru_cache
def load_pricing(path: Path = PRICING_FILE) -> dict[str, Any]:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def model_prices(model: str, pricing: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Verified prices for a model, or None (unknown model, or the file isn't verified yet)."""
    pricing = load_pricing() if pricing is None else pricing
    if not pricing.get("verified_by"):
        return None
    return (pricing.get("models") or {}).get(model)


def token_split(usage: dict[str, Any]) -> dict[str, int]:
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    pd = usage.get("prompt_tokens_details") or {}
    cd = usage.get("completion_tokens_details") or {}
    cached = int(pd.get("cached_tokens") or 0)
    write = int(pd.get("cache_write_tokens") or 0)
    return {
        "prompt_tokens": pt,
        "input_uncached": max(pt - cached - write, 0),
        "cache_write": write,
        "cached": cached,
        "output": ct,
        "reasoning": int(cd.get("reasoning_tokens") or 0),
    }


def price_tokens(tokens: dict[str, int], prices: dict[str, Any]) -> dict[str, Any]:
    """USD cost of one call. Long-context rates apply to the whole request above the threshold."""
    threshold = prices.get("long_context_threshold")
    long_ctx = bool(threshold) and tokens["prompt_tokens"] > int(threshold)
    rates = prices["long_context"] if long_ctx else prices["standard"]
    per = 1_000_000
    parts = {
        "input_uncached": tokens["input_uncached"] * rates["input"] / per,
        "cache_write": tokens["cache_write"] * rates["cache_write"] / per,
        "cached": tokens["cached"] * rates["cached_input"] / per,
        "output": tokens["output"] * rates["output"] / per,
    }
    return {"cost_usd": round(sum(parts.values()), 8), "cost_parts": {k: round(v, 8) for k, v in parts.items()},
            "long_context": long_ctx}


def estimate_prompt_tokens(messages: list[dict[str, Any]]) -> int:
    """Rough token estimate (chars / 4) for calls that failed without usage. Images are not counted."""
    chars = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            chars += sum(len(part.get("text", "")) for part in c if isinstance(part, dict))
        if m.get("tool_calls"):
            chars += len(json.dumps(m["tool_calls"]))
    return chars // 4


# ---------- ledger ----------

def ledger_path() -> Path:
    return get_settings().data_dir / "audit" / "llm_calls.jsonl"


def new_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:12]}"


def record(entry: dict[str, Any]) -> None:
    """Append one ledger line. Never raises: cost tracking must not break the pipeline."""
    try:
        path = ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, default=str)
        with _lock, path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # pragma: no cover - logged, never raised
        log.exception("could not write the LLM cost ledger")


def record_call(
    *,
    call_id: str,
    role: str,
    provider: str,
    model: str,
    request: dict[str, Any],
    started: float,
    status: str,
    http_status: int | None = None,
    error: str | None = None,
    response: dict[str, Any] | None = None,
    request_id: str | None = None,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    response = response or {}
    usage = response.get("usage") or {}
    entry: dict[str, Any] = {
        "type": "call",
        "call_id": call_id,
        "ts": time.time(),
        **{k: v for k, v in current_scope().items() if v is not None},
        "role": role,
        "provider": provider,
        "model": model,
        "request": request,
        "status": status,
        "http_status": http_status,
        "latency_ms": int((time.time() - started) * 1000),
        "response_id": response.get("id"),
        "request_id": request_id,
        "service_tier": response.get("service_tier"),
    }
    choices = response.get("choices") or []
    if choices:
        entry["finish_reason"] = choices[0].get("finish_reason")
    if error:
        entry["error"] = error[:500]
    if usage:
        entry["billing"] = "billed"
        entry["usage_raw"] = usage
        # Pricing must never break a call the provider already served (and billed): a bad pricing.yaml or an
        # unexpected usage shape is logged with cost_usd = null and repriced later.
        try:
            entry["tokens"] = token_split(usage)
            prices = model_prices(model)
            if prices:
                entry.update(price_tokens(entry["tokens"], prices))
            else:
                entry["cost_usd"] = None
                entry["cost_note"] = "prices not verified yet; reprice with scripts/cost_report.py"
        except Exception as e:
            log.exception("could not price LLM call %s", call_id)
            entry["cost_usd"] = None
            entry["cost_note"] = f"pricing failed ({type(e).__name__}: {e}); reprice with scripts/cost_report.py"
    elif status == "network_error":
        entry["billing"] = "unknown"
        entry["est_prompt_tokens"] = estimate_prompt_tokens(messages or [])
        entry["cost_usd"] = 0.0
    else:
        entry["billing"] = "not_billed"
        entry["cost_usd"] = 0.0
    record(entry)
    return entry


def annotate(call_id: str, note: str, **extra: Any) -> None:
    """Attach a follow-up fact to an earlier call (e.g. its reply was not valid JSON and had to be retried)."""
    record({"type": "note", "call_id": call_id, "ts": time.time(), "note": note,
            **{k: v for k, v in current_scope().items() if v is not None}, **extra})
