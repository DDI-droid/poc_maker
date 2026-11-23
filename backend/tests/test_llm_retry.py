"""Transient model-endpoint failures are retried (box1 live run: one dropped connection to the shared on-prem cluster
ended the whole clarify step); request errors and read timeouts are not."""

import httpx
import pytest

from pocmaker import costs, llm as llm_mod
from pocmaker.config import ModelConfig
from pocmaker.llm import LLM, LLMError

OK = {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 3, "completion_tokens": 1}}


def _llm(monkeypatch, outcomes, retries=2):
    """An LLM whose provider answers with `outcomes` in order (an exception instance is raised, an int is a status)."""
    rows, seen = [], []
    monkeypatch.setattr(costs, "record", lambda entry: rows.append(entry))
    monkeypatch.setattr(llm_mod, "RETRY_DELAYS", (0, 0, 0))

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        out = outcomes[min(len(seen) - 1, len(outcomes) - 1)]
        if isinstance(out, Exception):
            raise out
        return httpx.Response(out, json=OK if out == 200 else {"error": "x"})

    cfg = ModelConfig.model_validate({
        "providers": {"p": {"base_url": "http://model.test/v1", "retries": retries}},
        "roles": {"orchestrator": {"provider": "p", "model": "m"}},
        "default_role": "orchestrator"})
    client = LLM(cfg)
    client._clients["p"] = httpx.AsyncClient(base_url="http://model.test/v1", transport=httpx.MockTransport(handler))
    return client, rows, seen


async def test_dropped_connection_is_retried_and_each_attempt_audited(monkeypatch):
    client, rows, seen = _llm(monkeypatch, [httpx.ReadError("peer closed"), 200])
    res = await client.chat("orchestrator", [{"role": "user", "content": "hi"}])
    assert res.content == "hello" and len(seen) == 2
    assert [r["status"] for r in rows] == ["network_error", "ok"]
    assert rows[0]["call_id"] != rows[1]["call_id"] and res.call_id == rows[1]["call_id"]


async def test_overloaded_gateway_gives_up_after_the_configured_retries(monkeypatch):
    client, rows, seen = _llm(monkeypatch, [503], retries=2)
    with pytest.raises(LLMError, match="HTTP 503"):
        await client.chat("orchestrator", [{"role": "user", "content": "hi"}])
    assert len(seen) == 3 and [r["status"] for r in rows] == ["http_error"] * 3


@pytest.mark.parametrize("outcome", [400, httpx.ReadTimeout("slow")])
async def test_request_errors_and_read_timeouts_are_not_retried(monkeypatch, outcome):
    client, rows, seen = _llm(monkeypatch, [outcome, 200])
    with pytest.raises(LLMError):
        await client.chat("orchestrator", [{"role": "user", "content": "hi"}])
    assert len(seen) == 1


def test_default_timeout_covers_slow_on_prem_generations():
    """mimo's long generations take 1000-1340 s under load; the old 600 s default cut them off (not retried)."""
    from pocmaker.config import Provider

    assert Provider(base_url="http://x/v1").timeout_s >= 1400
