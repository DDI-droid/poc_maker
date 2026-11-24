"""The POC's own AI model is chosen in chat: provider (DPA Sutradhar, OpenAI, another OpenAI-compatible endpoint), then
model, then key (none for Sutradhar). Keys still never travel as chat or answer text."""

import pytest
from fastapi.testclient import TestClient

from pocmaker import config, pocllm, secrets
from pocmaker.stages import deploy
from tests.test_core import FakeLLM

USER_KEY = "sk-user-openai-key-1234567890abcd"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    from pocmaker import api

    listed: list[str] = []

    async def fake_models(base_url, key=None):
        return list(listed)

    monkeypatch.setattr(pocllm, "models", fake_models)
    with TestClient(api.app) as c:
        api.state["orch"].llm = FakeLLM()
        api.state["orch"].run = lambda pid, step: None
        yield c, api, listed
    config.get_settings.cache_clear()


def _start(c, api):
    pid = c.post("/api/projects", json={}).json()["id"]
    p = api.state["store"].get(pid)
    # What plan.py does when the plan lists LLM_API_KEY: the chat flow starts and owns the key.
    needs = [{"name": "LLM_API_KEY", "service": "OpenAI", "purpose": "invoice summaries"}]
    assert pocllm.needs_llm(needs)
    pocllm.start(api.state["orch"], p, purpose="invoice summaries")
    secrets.register(api.state["orch"], p, needs, asked_by="planner")
    return pid


def _open(c, pid, topic=None):
    qs = [q for q in c.get(f"/api/projects/{pid}").json()["questions"] if q["answer"] is None]
    return [q for q in qs if topic is None or q["topic"] == topic or (topic == "key" and q["kind"] == "secret")]


def _answer(c, pid, q, text):
    r = c.post(f"/api/projects/{pid}/questions/{q['id']}/answer", json={"answer": text})
    assert r.status_code == 200, r.text


def test_sutradhar_needs_no_key_and_the_poc_gets_its_url_and_model(client):
    c, api, listed = client
    listed += ["mimo-v2.6-flash", "deepseek-v4-flash-dspark"]
    pid = _start(c, api)
    [prov] = _open(c, pid)  # only the provider question: no generic key request yet
    assert prov["topic"] == "llm-provider" and prov["options"][0].startswith("DPA Sutradhar")
    msgs = c.get(f"/api/projects/{pid}").json()["messages"]
    assert msgs[-1]["meta"]["kind"] == "llm-setup" and "Sutradhar" in msgs[-1]["content"]
    _answer(c, pid, prov, prov["options"][0])
    [model] = _open(c, pid, "llm-model")
    assert model["options"] == ["mimo-v2.6-flash", "deepseek-v4-flash-dspark"]
    _answer(c, pid, model, "mimo-v2.6-flash")
    assert _open(c, pid) == []  # no key question for Sutradhar
    p = api.state["store"].get(pid)
    env = deploy._app_env(p)
    s = config.get_settings()
    assert env["LLM_BASE_URL"] == s.sutradhar_base_url and env["LLM_MODEL"] == "mimo-v2.6-flash"
    assert env["LLM_API_KEY"] == pocllm.NO_KEY
    assert "no key is needed" in c.get(f"/api/projects/{pid}").json()["messages"][-1]["content"]


def test_openai_asks_for_the_key_in_a_masked_field_after_the_model(client):
    c, api, _ = client
    pid = _start(c, api)
    [prov] = _open(c, pid)
    _answer(c, pid, prov, pocllm.OPENAI)
    [model] = _open(c, pid, "llm-model")
    assert model["options"] == ["gpt-6-luna"]
    _answer(c, pid, model, "gpt-6-luna")
    [key] = _open(c, pid, "key")
    assert key["secret_name"] == "LLM_API_KEY" and key["kind"] == "secret" and "OpenAI" in key["text"]
    env = deploy._app_env(api.state["store"].get(pid))
    assert env["LLM_BASE_URL"] == pocllm.OPENAI_URL and "LLM_API_KEY" not in env  # no key until the user adds one
    r = c.put(f"/api/projects/{pid}/secrets/LLM_API_KEY", json={"value": USER_KEY})
    assert r.status_code == 200 and USER_KEY not in r.text
    assert deploy._app_env(api.state["store"].get(pid))["LLM_API_KEY"] == USER_KEY
    assert USER_KEY not in c.get(f"/api/projects/{pid}").text  # never in chat, answers or metadata


def test_another_endpoint_asks_for_a_valid_url_then_a_typed_model_then_the_key(client):
    c, api, _ = client
    pid = _start(c, api)
    [prov] = _open(c, pid)
    _answer(c, pid, prov, pocllm.OTHER)
    [url] = _open(c, pid, "llm-base-url")
    _answer(c, pid, url, "my server")
    [url] = _open(c, pid, "llm-base-url")  # re-asked: not a URL
    assert "not a URL" in url["text"]
    _answer(c, pid, url, "http://10.0.0.5:8000/v1/")
    [model] = _open(c, pid, "llm-model")
    assert model["options"] == [] and "type its id" in model["text"]  # the endpoint listed nothing
    _answer(c, pid, model, "qwen-72b")
    [key] = _open(c, pid, "key")
    assert key["secret_name"] == "LLM_API_KEY"
    env = deploy._app_env(api.state["store"].get(pid))
    assert env["LLM_BASE_URL"] == "http://10.0.0.5:8000/v1" and env["LLM_MODEL"] == "qwen-72b"


def test_deploy_scan_does_not_ask_for_the_llm_key_while_the_chat_flow_owns_it(client):
    c, api, _ = client
    pid = _start(c, api)
    p = api.state["store"].get(pid)
    secrets.register(api.state["orch"], p, ["LLM_API_KEY", "MAPS_API_KEY"], asked_by="deploy")
    keys = [q["secret_name"] for q in _open(c, pid, "key")]
    assert keys == ["MAPS_API_KEY"]  # other keys are still asked for as before


def test_answering_twice_does_not_advance_the_flow_twice(client):
    c, api, _ = client
    pid = _start(c, api)
    [prov] = _open(c, pid)
    _answer(c, pid, prov, pocllm.OPENAI)
    _answer(c, pid, prov, pocllm.OPENAI)
    assert len(_open(c, pid, "llm-model")) == 1


def test_ai_features_get_the_model_flow_even_if_the_planner_omits_the_key():
    """box1 live test: stack.ai described a chat-model call and a task built it, but the plan had no "secrets"."""
    from pocmaker.stages import plan as plan_mod

    base = {"tasks": [{"id": "t1", "title": "Explain flags AI proxy", "files": ["app/ai.py"]}]}
    p1 = plan_mod.normalise({**base, "stack": {"ai": "OpenAI chat completions for Explain flags only"}})
    assert [s["name"] for s in p1["secrets"]] == ["LLM_API_KEY"] and pocllm.needs_llm(p1["secrets"])
    for no_ai in ("None (rule-based only)", "none", "N/A", "", "-", "no AI"):
        assert plan_mod.normalise({**base, "stack": {"ai": no_ai}})["secrets"] == [], no_ai
    via_task = {"tasks": [{"id": "t1", "title": "x", "files": ["a.py"], "description": "reads LLM_MODEL"}], "stack": {}}
    assert pocllm.needs_llm(plan_mod.normalise(via_task)["secrets"])
    listed = {**base, "stack": {"ai": "chat model"}, "secrets": [{"name": "LLM_API_KEY", "service": "OpenAI"}]}
    assert len(plan_mod.normalise(listed)["secrets"]) == 1  # not added twice
