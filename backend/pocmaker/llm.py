"""OpenAI-compatible chat client with per-role model routing.

Works against Ollama, vLLM, LM Studio and any gateway (e.g. Sutradhar) that serves /v1/chat/completions.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .config import ModelConfig, get_models

THINK_RE = re.compile(r"<think>.*?</think>", re.S)
FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


class LLMError(RuntimeError):
    pass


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
    ) -> ChatResult:
        rm = self.config.role(role)
        body: dict[str, Any] = {
            "model": rm.model,
            "messages": messages,
            "temperature": rm.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or rm.max_tokens,
            "stream": False,
        }
        if tools and rm.supports_tools:
            body["tools"] = tools
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update(rm.extra_body)
        try:
            r = await self._client(rm.provider).post("/chat/completions", json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"{rm.provider}/{rm.model} unreachable: {e}") from e
        if r.status_code >= 400:
            raise LLMError(f"{rm.provider}/{rm.model} HTTP {r.status_code}: {r.text[:300]}")
        choice = r.json()["choices"][0]
        msg = choice["message"]
        truncated = choice.get("finish_reason") == "length"
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            args = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(args) if isinstance(args, str) else args
            except json.JSONDecodeError:
                parsed = {"_raw": args}
            calls.append(ToolCall(id=tc.get("id") or fn.get("name", "call"), name=fn.get("name", ""), arguments=parsed))
        return ChatResult(content=strip_think(msg.get("content") or ""), tool_calls=calls, raw_message=msg, truncated=truncated)

    async def complete_json(self, role: str, system: str, user: str | list[dict[str, Any]], retries: int = 2) -> Any:
        """Ask for a JSON object; re-prompt with the parse error if the model strays."""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system + "\n\nReply with a single JSON object only. No prose, no code fences."},
            {"role": "user", "content": user},
        ]
        last_err: Exception | None = None
        for _ in range(retries + 1):
            res = await self.chat(role, messages, json_mode=True)
            try:
                return parse_json(res.content)
            except LLMError as e:
                last_err = e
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

    async def aclose(self) -> None:
        for c in self._clients.values():
            await c.aclose()
