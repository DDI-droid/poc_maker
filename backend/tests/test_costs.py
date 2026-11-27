"""Cost ledger: every call (ok, HTTP error, network error, unusable reply) is recorded and priced correctly."""

import json
import runpy
import sys

import httpx
import pytest

from pocmaker import costs
from pocmaker.config import ModelConfig, get_settings
from pocmaker.llm import LLM, LLMError

PRICING = {
    "verified_by": "test", "verified_on": "2026-11-19",
    "models": {"m-test": {
        "long_context_threshold": 272000,
        "standard": {"input": 0.10, "cached_input": 0.01, "cache_write": 0.125, "output": 0.50},
        "long_context": {"input": 0.20, "cached_input": 0.02, "cache_write": 0.25, "output": 0.75},
    }},
}

USAGE = {"prompt_tokens": 10_000, "completion_tokens": 2_000, "total_tokens": 12_000,
         "prompt_tokens_details": {"cached_tokens": 6_000, "cache_write_tokens": 3_000},
         "completion_tokens_details": {"reasoning_tokens": 1_500}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    monkeypatch.setattr(costs, "load_pricing", lambda *a, **k: PRICING)
    yield tmp_path
    get_settings.cache_clear()


def make_llm(handler):
    cfg = ModelConfig.model_validate({
        "providers": {"p": {"base_url": "https://example.test/v1", "api_key_env": "NOPE"}},
        "roles": {"orchestrator": {"provider": "p", "model": "m-test", "token_param": "max_completion_tokens",
                                   "temperature": None, "max_tokens": 1000,
                                   "extra_body": {"reasoning_effort": "high"},
                                   "tool_extra_body": {"reasoning_effort": "none"}}},
    })
    llm = LLM(cfg)
    llm._clients["p"] = httpx.AsyncClient(base_url="https://example.test/v1", transport=httpx.MockTransport(handler))
    return llm


def ledger(tmp_path):
    return [json.loads(l) for l in (tmp_path / "audit" / "llm_calls.jsonl").read_text().splitlines()]


def ok_reply(content="hi", usage=USAGE):
    return httpx.Response(200, headers={"x-request-id": "req_1"}, json={
        "id": "chatcmpl_1", "service_tier": "default", "usage": usage,
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]})


def test_token_split_and_pricing():
    t = costs.token_split(USAGE)
    assert t == {"prompt_tokens": 10_000, "input_uncached": 1_000, "cache_write": 3_000, "cached": 6_000,
                 "output": 2_000, "reasoning": 1_500}
    p = costs.price_tokens(t, PRICING["models"]["m-test"])
    # 1000*0.10 + 3000*0.125 + 6000*0.01 + 2000*0.50 = 100 + 375 + 60 + 1000 = 1535 per 1M -> $0.001535
    assert p["cost_usd"] == pytest.approx(0.001535)
    assert p["long_context"] is False
    big = {**t, "prompt_tokens": 300_000, "input_uncached": 300_000, "cache_write": 0, "cached": 0}
    assert costs.price_tokens(big, PRICING["models"]["m-test"])["long_context"] is True
    assert costs.price_tokens(big, PRICING["models"]["m-test"])["cost_usd"] == pytest.approx(300_000 * 0.20 / 1e6 + 2_000 * 0.75 / 1e6)


async def test_ok_call_is_recorded_with_scope_and_tool_reasoning_override(env):
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return ok_reply()

    llm = make_llm(handler)
    with costs.cost_scope(project_id="poc_x", stage="survey", agent="survey:ui", round=1, step=2):
        await llm.chat("orchestrator", [{"role": "user", "content": "x"}], tools=[{"type": "function", "function": {"name": "f"}}])
        await llm.chat("orchestrator", [{"role": "user", "content": "y"}])
    assert sent[0]["reasoning_effort"] == "none" and sent[1]["reasoning_effort"] == "high"
    assert "temperature" not in sent[0] and sent[0]["max_completion_tokens"] == 1000 and "max_tokens" not in sent[0]
    e = ledger(env)[0]
    assert (e["project_id"], e["stage"], e["agent"], e["round"], e["step"]) == ("poc_x", "survey", "survey:ui", 1, 2)
    assert e["status"] == "ok" and e["billing"] == "billed" and e["request_id"] == "req_1"
    assert e["request"]["purpose"] == "agent-step" and e["request"]["reasoning_effort"] == "none"
    assert e["cost_usd"] == pytest.approx(0.001535)


async def test_http_error_is_recorded_not_billed(env):
    llm = make_llm(lambda req: httpx.Response(400, headers={"x-request-id": "req_bad"}, json={"error": {"message": "bad param"}}))
    with pytest.raises(LLMError):
        await llm.chat("orchestrator", [{"role": "user", "content": "x"}])
    e = ledger(env)[0]
    assert (e["status"], e["http_status"], e["billing"], e["cost_usd"]) == ("http_error", 400, "not_billed", 0.0)
    assert "bad param" in e["error"] and e["request_id"] == "req_bad"


async def test_network_error_is_recorded_with_unknown_billing(env):
    def handler(req):
        raise httpx.ReadTimeout("timed out", request=req)

    llm = make_llm(handler)
    with pytest.raises(LLMError):
        await llm.chat("orchestrator", [{"role": "user", "content": "a" * 4000}])
    e = ledger(env)[0]
    assert (e["status"], e["billing"]) == ("network_error", "unknown")
    assert e["est_prompt_tokens"] == 1000


async def test_unusable_json_reply_is_marked_wasted(env):
    replies = iter([ok_reply("not json at all"), ok_reply('{"ok": true}')])
    llm = make_llm(lambda req: next(replies))
    assert await llm.complete_json("orchestrator", "sys", "user", purpose="clarify:turn") == {"ok": True}
    rows = ledger(env)
    calls = [r for r in rows if r["type"] == "call"]
    notes = [r for r in rows if r["type"] == "note"]
    assert [c["attempt"] for c in calls] == [1, 2]
    assert all(c["request"]["purpose"] == "clarify:turn" for c in calls)
    assert len(notes) == 1 and notes[0]["call_id"] == calls[0]["call_id"] and "wasted" in notes[0]["note"]


async def test_unverified_prices_record_tokens_without_cost(env, monkeypatch):
    monkeypatch.setattr(costs, "load_pricing", lambda *a, **k: {**PRICING, "verified_by": None})
    llm = make_llm(lambda req: ok_reply())
    await llm.chat("orchestrator", [{"role": "user", "content": "x"}])
    e = ledger(env)[0]
    assert e["cost_usd"] is None and e["tokens"]["output"] == 2_000


async def test_cost_report_runs(env, monkeypatch, capsys):
    llm = make_llm(lambda req: ok_reply())
    with costs.cost_scope(project_id="poc_x", stage="plan", agent="planner"):
        await llm.chat("orchestrator", [{"role": "user", "content": "x"}])
    csv_path = env / "audit.csv"
    monkeypatch.setattr(sys, "argv", ["cost_report.py", "--calls", "--csv", str(csv_path)])
    runpy.run_path(str(__import__("pathlib").Path(__file__).parent.parent / "scripts" / "cost_report.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "TOTAL: 1 calls" in out and "plan / planner" in out and "$0.0015" in out
    assert csv_path.read_text().count("\n") == 2
