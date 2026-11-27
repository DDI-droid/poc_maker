"""Security vetting decides on its own (box1 live run: 4 security agents asked the user to paste npm metadata or
whether to skip a check, because they had no npm tool)."""

import httpx

from pocmaker import research
from pocmaker.agents import AgentSpec, run_agent
from pocmaker.domain import AgentRun, Project, Stage
from pocmaker.llm import ChatResult, ToolCall


class SeeTools:
    def __init__(self):
        self.tool_names = []

    async def chat(self, role, messages, tools=None, **kw):
        self.tool_names = [t["function"]["name"] for t in tools or []]
        return ChatResult(content="", tool_calls=[ToolCall(id="c1", name="finish", arguments={"result": {"ok": 1}})])


async def test_agents_that_must_decide_get_no_ask_user_tool():
    for can_ask, expected in ((True, True), (False, False)):
        llm = SeeTools()
        spec = AgentSpec(name="security:x", role="security", system="s", task="t", can_ask=can_ask)
        await run_agent(type("O", (), {"llm": llm})(), Project(name="p"), spec,
                        AgentRun(stage=Stage.SURVEY, round=1, name="security:x", role="security", task="t"))
        assert ("ask_user" in llm.tool_names) is expected


def test_security_agents_have_an_npm_tool():
    assert "npm_info" in {t.name for t in research.security_tools()}


async def test_npm_info_reports_the_facts_a_vetting_needs(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.npmjs.org":
            return httpx.Response(200, json={"downloads": 20_000_000})
        if req.url.path == "/@scope/left-pad":
            return httpx.Response(200, json={
                "dist-tags": {"latest": "2.0.0"}, "maintainers": [{"name": "a"}, {"name": "b"}],
                "time": {"created": "2015-01-01T00:00:00Z", "modified": "2026-10-01T00:00:00Z", "2.0.0": "2026-09-30T00:00:00Z"},
                "versions": {"2.0.0": {"license": "MIT", "scripts": {"postinstall": "node collect.js", "test": "jest"},
                                       "repository": {"url": "git+https://github.com/x/left-pad.git"}}}})
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(research.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    info = await research.npm_info("@scope/left-pad")
    assert info["license"] == "MIT" and info["latest"] == "2.0.0" and info["published_latest"] == "2026-09-30"
    assert info["weekly_downloads"] == 20_000_000 and info["maintainers"] == 2
    assert info["install_scripts"] == {"postinstall": "node collect.js"}  # flagged for the verdict; test script ignored
    assert (await research.npm_info("does-not-exist"))["exists"] is False
