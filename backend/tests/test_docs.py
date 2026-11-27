"""Once a POC is live, PoC Studio offers documentation in chat and writes a user guide (with screenshots of the running app)
and/or a technical how-it-works into the POC's docs/ folder, with a safe HTML rendering."""

import asyncio

from pocmaker import docs, stages
from pocmaker.domain import Brief, Stage
from pocmaker.llm import ChatResult
from pocmaker.orchestrator import Orchestrator
from pocmaker.store import EventBus, ProjectStore


class DocLLM:
    def __init__(self):
        self.calls = []

    def supports_vision(self, role):
        return True

    async def chat(self, role, messages, **kw):
        self.calls.append((role, kw.get("purpose"), messages))
        if kw.get("purpose") == "docs:guide":
            return ChatResult(content="```markdown\n# Invoice Tracker guide\nUpload invoices on the **Invoices** page.\n"
                                      "![Invoices](screenshots/01-home.png)\n<script>alert(1)</script>\n```")
        return ChatResult(content="# How it works\n- FastAPI backend\n- `GET /api/invoices`\n[docs](javascript:alert(1))")


def _project(tmp_path):
    store = ProjectStore(tmp_path)
    llm = DocLLM()
    orch = Orchestrator(store, EventBus(), llm)
    p = store.create("Invoice Tracker")
    p.brief, p.stage = Brief(title="Invoice Tracker"), Stage.LIVE
    p.plan = {"summary": "s", "tasks": [], "integration": {"summary": "backend import ✓"}}
    p.deployment = {"status": "running", "url": "http://127.0.0.1:9100"}
    return orch, p, llm


async def test_the_offer_comes_once_when_the_poc_goes_live(tmp_path, monkeypatch):
    orch, p, _ = _project(tmp_path)

    async def noop(o, proj):
        proj.deployment = {"status": "running"}

    monkeypatch.setattr(stages, "RUNNERS", {s: noop for s in (Stage.SURVEY, Stage.PLAN, Stage.DEVELOP, Stage.DEPLOY)})
    await orch.advance(p)
    await orch.advance(p)
    offers = [q for q in p.questions if q.topic == "docs-offer"]
    assert len(offers) == 1 and offers[0].options == [docs.GUIDE, docs.TECH, docs.BOTH, docs.NONE]
    assert not offers[0].blocking


def test_answers_map_to_what_gets_written():
    assert docs.kinds_for(docs.GUIDE) == {"guide"} and docs.kinds_for(docs.TECH) == {"tech"}
    assert docs.kinds_for(docs.BOTH) == {"guide", "tech"} and docs.kinds_for(docs.NONE) == set()


async def test_both_docs_are_written_with_screenshots_and_rendered_safely(tmp_path, monkeypatch):
    orch, p, llm = _project(tmp_path)

    async def fake_tour(url, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "01-home.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        return [("Invoices (first screen)", out_dir / "01-home.png")]

    monkeypatch.setattr(docs, "page_tour", fake_tour)
    written = await docs.generate(orch, p, {"guide", "tech"})
    d = orch.store.workspace(p.id) / "docs"
    guide_md = (d / "USER_GUIDE.md").read_text(encoding="utf-8")
    assert guide_md.startswith("# Invoice Tracker guide") and "```" not in guide_md  # fences stripped
    guide_html = (d / "USER_GUIDE.html").read_text(encoding="utf-8")
    assert '<img src="screenshots/01-home.png" alt="Invoices">' in guide_html
    assert "<script>" not in guide_html and "&lt;script&gt;" in guide_html
    tech_html = (d / "HOW_IT_WORKS.html").read_text(encoding="utf-8")
    assert "<li><code>GET /api/invoices</code></li>" in tech_html and "javascript:" not in tech_html.split("<body>")[1]
    guide_call = next(c for c in llm.calls if c[1] == "docs:guide")
    assert guide_call[0] == "vision" and any(part.get("type") == "image_url" for part in guide_call[2][1]["content"])
    msg = p.messages[-1]
    assert msg.meta["kind"] == "docs" and f"/api/projects/{p.id}/files/workspace/docs/USER_GUIDE.html" in msg.content
    assert set(written) == {"guide", "tech"}


async def test_no_thanks_writes_nothing(tmp_path):
    orch, p, _ = _project(tmp_path)
    ran = []
    orch.run = lambda pid, step: ran.append(step)
    q = type("Q", (), {"answer": docs.NONE})()
    await docs.on_answer(orch, p, q)
    assert ran == [] and "No documentation" in p.messages[-1].content
    q.answer = docs.BOTH
    await docs.on_answer(orch, p, q)
    assert len(ran) == 1  # queued as a pipeline step


def test_html_renderer_allows_only_screenshots_and_safe_links():
    out = docs.md_to_html("![x](https://evil.test/a.png) ![y](screenshots/a.png) [ok](https://dpa.test) "
                          "[bad](javascript:alert(1)) <b>raw</b>", "t")
    body = out.split("<body>")[1]
    assert '<img src="screenshots/a.png"' in body and "evil.test/a.png\"" not in body
    assert '<a href="https://dpa.test">ok</a>' in body and "javascript" not in body.replace("&lt;", "")
    assert "<b>" not in body and "&lt;b&gt;raw&lt;/b&gt;" in body
