"""OpenAI-compatible chat client with per-role model routing.

Works against Ollama, vLLM, LM Studio and any gateway (e.g. Sutradhar) that serves /v1/chat/completions.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from . import costs
from .config import ModelConfig, RoleModel, get_models, get_settings

log = logging.getLogger(__name__)

# Voice input: speech-to-text through the provider's OpenAI-compatible /audio/transcriptions endpoint.
TRANSCRIBE_ROLE = "transcribe"
TRANSCRIBE_PROMPT = "PoC Studio chat: product ideas, features, change requests; may mix Hindi and English."
# The endpoint picks the decoder from the file name, so a name without a known extension gets one from the mime type.
AUDIO_EXT = {"audio/webm": ".webm", "video/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".mp4",
             "audio/x-m4a": ".m4a", "audio/m4a": ".m4a", "audio/mpeg": ".mp3", "audio/wav": ".wav",
             "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/flac": ".flac"}
AUDIO_SUFFIXES = {".flac", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".oga", ".wav", ".webm"}

THINK_RE = re.compile(r"<think>.*?</think>", re.S)
FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)

# Transient failures worth another attempt: the connection dropped or the gateway was briefly overloaded. A read
# timeout is not retried (the full timeout_s was already spent); 4xx other than 429 are the request's own fault.
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_DELAYS = (5, 30, 90)


def _transient(e: httpx.HTTPError) -> bool:
    return isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.WriteError,
                          httpx.RemoteProtocolError, httpx.PoolTimeout))


class LLMError(RuntimeError):
    pass


class TranscriptionUnavailable(LLMError):
    """models.yaml has no `transcribe` role (or it names an unknown provider): voice input is off."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_message: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False  # hit max_tokens
    call_id: str = ""  # ledger id (costs.py)


def strip_think(text: str) -> str:
    text = THINK_RE.sub("", text or "")
    # An unterminated <think> (truncated output) leaves only reasoning; drop it.
    if "<think>" in text:
        text = text.split("<think>")[0]
    return text.strip()


def parse_json(text: str) -> Any:
    """Parse JSON from a model reply that may wrap it in prose, fences or <think> blocks."""
    text = strip_think(text)
    candidates = [text] + FENCE_RE.findall(text)
    for c in candidates:
        try:
            return json.loads(c.strip())
        except Exception:
            pass
    # Fall back to the outermost {...} or [...] span.
    for open_, close in (("{", "}"), ("[", "]")):
        start, end = text.find(open_), text.rfind(close)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                continue
    raise LLMError(f"model did not return JSON: {text[:300]!r}")


def image_part(path: Path, mime: str = "image/png") -> dict[str, Any]:
    b64 = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}


class LLM:
    def __init__(self, config: ModelConfig | None = None) -> None:
        self.config = config or get_models()
        self._clients: dict[str, httpx.AsyncClient] = {}

    def _client(self, provider_name: str) -> httpx.AsyncClient:
        if provider_name not in self._clients:
            prov = self.config.providers[provider_name]
            headers = {"Authorization": f"Bearer {prov.api_key}"} if prov.api_key else {}
            self._clients[provider_name] = httpx.AsyncClient(
                base_url=prov.base_url.rstrip("/"), headers=headers, timeout=prov.timeout_s
            )
        return self._clients[provider_name]

    async def _backoff(self, call_id: str, rm: RoleModel, attempt: int, why: str) -> None:
        delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
        log.warning("llm retry %s %s/%s attempt %d failed (%s); retrying in %ss", call_id, rm.provider, rm.model,
                    attempt + 1, why[:200], delay)
        await asyncio.sleep(delay)

    def describe(self) -> dict[str, Any]:
        return {
            role: {"provider": r.provider, "model": r.model, "tools": r.supports_tools, "vision": r.supports_vision}
            for role, r in self.config.roles.items()
        }

    def supports_vision(self, role: str) -> bool:
        return self.config.role(role).supports_vision

    async def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in self.config.providers:
            try:
                r = await self._client(name).get("/models", timeout=5)
                r.raise_for_status()
                out[name] = {"ok": True, "models": [m.get("id") for m in r.json().get("data", [])]}
            except Exception as e:  # report, don't raise: the UI shows provider status
                out[name] = {"ok": False, "error": str(e)[:200]}
        return out

    async def chat(
        self,
        role: str,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        purpose: str | None = None,
    ) -> ChatResult:
        rm = self.config.role(role)
        budget = max_tokens or rm.max_tokens
        if max_tokens and rm.token_param == "max_completion_tokens":
            # Reasoning tokens count against this cap: never go below the role's budget.
            budget = max(max_tokens, rm.max_tokens)
        body: dict[str, Any] = {
            "model": rm.model,
            "messages": messages,
            rm.token_param: budget,
            "stream": False,
        }
        if rm.temperature is not None:  # None: the model only takes its default
            body["temperature"] = rm.temperature if temperature is None else temperature
        with_tools = bool(tools and rm.supports_tools)
        if with_tools:
            body["tools"] = tools
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update(rm.extra_body)
        if with_tools:
            body.update(rm.tool_extra_body)  # e.g. gpt-6-luna: function tools need reasoning_effort "none"

        call_id = costs.new_call_id()
        started = time.time()
        request_meta = {
            "purpose": purpose or ("agent-step" if with_tools else "json" if json_mode else "chat"),
            "reasoning_effort": body.get("reasoning_effort"),
            "tools": len(tools or []) if with_tools else 0,
            "json_mode": json_mode,
            "max_tokens": budget,
            "messages": len(messages),
        }
        ledger = dict(call_id=call_id, role=role, provider=rm.provider, model=rm.model, request=request_meta,
                      started=started, messages=messages)
        retries = self.config.providers[rm.provider].retries
        for attempt in range(retries + 1):
            last = attempt == retries
            try:
                r = await self._client(rm.provider).post("/chat/completions", json=body)
            except httpx.HTTPError as e:
                # Every attempt is its own ledger row (a dropped request may still have been billed).
                costs.record_call(**ledger, status="network_error", error=f"{type(e).__name__}: {e}")
                if last or not _transient(e):
                    raise LLMError(f"{rm.provider}/{rm.model} unreachable: {type(e).__name__} {e}") from e
                await self._backoff(call_id, rm, attempt, f"{type(e).__name__} {e}")
                ledger.update(call_id=costs.new_call_id(), started=time.time())
                continue
            request_id = r.headers.get("x-request-id")
            if r.status_code >= 400:
                costs.record_call(**ledger, status="http_error", http_status=r.status_code, error=r.text,
                                  request_id=request_id)
                if last or r.status_code not in RETRY_STATUS:
                    raise LLMError(f"{rm.provider}/{rm.model} HTTP {r.status_code}: {r.text[:300]}")
                await self._backoff(call_id, rm, attempt, f"HTTP {r.status_code}")
                ledger.update(call_id=costs.new_call_id(), started=time.time())
                continue
            break
        call_id = ledger["call_id"]
        data: Any = None
        try:
            data = r.json()
            choice = data["choices"][0]
            msg = choice["message"]
        except Exception as e:  # still record it: a 200 with usage but no usable choice is billed
            costs.record_call(**ledger, status="bad_response", http_status=r.status_code, error=r.text,
                              request_id=request_id, response=data if isinstance(data, dict) else None)
            raise LLMError(f"{rm.provider}/{rm.model} returned an unreadable response: {e}") from e
        truncated = choice.get("finish_reason") == "length"
        entry = costs.record_call(**ledger, status="truncated" if truncated else "ok", http_status=r.status_code,
                                  response=data, request_id=request_id)
        tok = entry.get("tokens") or {}
        log.info("llm %s %s %s/%s in=%s out=%s reasoning=%s cost=%s", call_id, role, rm.provider, rm.model,
                 tok.get("prompt_tokens"), tok.get("output"), tok.get("reasoning"), entry.get("cost_usd"))
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            args = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(args) if isinstance(args, str) else args
            except json.JSONDecodeError:
                parsed = {"_raw": args}
            calls.append(ToolCall(id=tc.get("id") or fn.get("name", "call"), name=fn.get("name", ""), arguments=parsed))
        return ChatResult(content=strip_think(msg.get("content") or ""), tool_calls=calls, raw_message=msg,
                          truncated=truncated, call_id=call_id)

    async def complete_json(self, role: str, system: str, user: str | list[dict[str, Any]], retries: int = 2,
                            purpose: str | None = None) -> Any:
        """Ask for a JSON object; re-prompt with the parse error if the model strays."""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system + "\n\nReply with a single JSON object only. No prose, no code fences."},
            {"role": "user", "content": user},
        ]
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            with costs.cost_scope(attempt=attempt + 1):
                res = await self.chat(role, messages, json_mode=True, purpose=purpose)
            try:
                return parse_json(res.content)
            except LLMError as e:
                last_err = e
                # The call was billed but its output was unusable: mark it so the audit shows wasted spend.
                costs.annotate(res.call_id, "wasted: reply was not valid JSON" + (" (truncated)" if res.truncated else ""),
                               purpose=purpose, attempt=attempt + 1, retried=attempt < retries)
                if res.truncated:
                    # Don't echo a huge cut-off reply back; ask for a tighter one from scratch.
                    messages = messages[:2] + [{"role": "user", "content":
                        "Your previous reply was cut off by the length limit. Reply again with the same JSON "
                        "but much more concise: short descriptions, fewer words, no repetition."}]
                    continue
                messages += [
                    {"role": "assistant", "content": res.content},
                    {"role": "user", "content": "That was not valid JSON. Reply again with only the JSON object."},
                ]
        raise last_err or LLMError("no JSON")

    def can_transcribe(self) -> bool:
        return self.config.optional_role(TRANSCRIBE_ROLE) is not None

    async def transcribe(self, audio: bytes, filename: str, mime: str) -> str:
        """Speech to text with the `transcribe` role's model (OpenAI-compatible POST /audio/transcriptions).

        Same client as chat (provider base_url, key header, timeout). One attempt: a person is waiting and can retry.
        Logged, not written to the cost ledger: usage comes back as audio/text input tokens, which
        costs.record_call neither splits nor prices. Errors never carry the provider's reply (it may quote the key).
        """
        rm = self.config.optional_role(TRANSCRIBE_ROLE)
        if rm is None:
            raise TranscriptionUnavailable("voice input is not configured: models.yaml has no 'transcribe' role")
        mime = (mime or "").split(";")[0].strip().lower() or "application/octet-stream"
        name = Path(filename or "").name or "speech"
        if Path(name).suffix.lower() not in AUDIO_SUFFIXES:
            name = Path(name).stem + AUDIO_EXT.get(mime, ".webm")
        data = {"model": rm.model, "prompt": TRANSCRIBE_PROMPT}
        language = get_settings().transcribe_language
        if language:
            data["language"] = language
        key = self.config.providers[rm.provider].api_key
        started = time.time()
        try:
            r = await self._client(rm.provider).post("/audio/transcriptions", data=data,
                                                     files={"file": (name, audio, mime)})
        except httpx.HTTPError as e:
            log.warning("transcribe %s/%s unreachable: %s %s", rm.provider, rm.model, type(e).__name__, e)
            raise LLMError(f"the transcription service is unreachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            body = r.text[:300]
            if key:
                body = body.replace(key, "***")
            log.warning("transcribe %s/%s HTTP %s: %s", rm.provider, rm.model, r.status_code, body)
            raise LLMError(f"the transcription service answered HTTP {r.status_code}")
        try:
            out = r.json()
            text = out["text"]
            if not isinstance(text, str):
                raise TypeError(type(text).__name__)
        except Exception as e:
            log.warning("transcribe %s/%s unreadable response: %s", rm.provider, rm.model, e)
            raise LLMError("the transcription service returned an unreadable response") from e
        log.info("transcribe %s/%s %s %d bytes in %d ms -> %d chars usage=%s", rm.provider, rm.model, mime, len(audio),
                 int((time.time() - started) * 1000), len(text), out.get("usage"))
        return text.strip()

    async def aclose(self) -> None:
        for c in self._clients.values():
            await c.aclose()
