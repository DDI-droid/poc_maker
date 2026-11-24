"""Documentation for a live POC, offered in chat once it is deployed.

"Your POC is live. Want documentation?" -> a user guide with screenshots of the running app, a technical "how it
works", both, or none. Screenshots come from a tour of the deployed app's own pages; the guide is written from those
screenshots (vision model) and the plan, the technical doc from the plan, the contracts, the files and the build
checks. Both are saved in the POC's docs/ folder as Markdown, plus an HTML rendering (escaped; only screenshots and
http(s)/relative links allowed) that opens from the chat with its images.
"""

from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import acceptance
from .domain import Project, Question
from .llm import image_part
from .workspace import Workspace

if TYPE_CHECKING:
    from .orchestrator import Orchestrator

log = logging.getLogger(__name__)

GUIDE, TECH, BOTH, NONE = "User guide with screenshots", "How it works (technical)", "Both", "No thanks"
MAX_PAGES = 6

GUIDE_PROMPT = """You write the user guide for a web app, for the people who will use it (not developers).
Markdown only. Sections: a title; what the app is for (2-3 sentences); getting started; then one section per screen
(what you see there and how to do each main task, step by step); short tips. Embed each screenshot where it belongs
with exactly ![<caption>](screenshots/<file name>) using the file names listed. Describe only what the screenshots and
the plan show; never invent features, data or URLs."""

TECH_PROMPT = """You write HOW_IT_WORKS.md for developers who will run or extend this app. Markdown only. Sections:
overview; architecture (frontend, backend, data, AI if any); the main modules and what each does (from the file
tree); the API routes and the data model (from the contracts); how the AI feature is configured if there is one
(LLM_BASE_URL, LLM_MODEL, LLM_API_KEY: the provider is chosen per deployment, keys are never in the code); how to run
it locally and in Docker; how it was checked (the build checks and acceptance tests listed). Use only facts from the
inputs; say "not specified" rather than guessing."""


def offer(orch: "Orchestrator", p: Project) -> None:
    """Ask once per POC, right after it first goes live (non-blocking)."""
    if any(q.topic == "docs-offer" for q in p.questions):
        return
    q = Question(asked_by="orchestrator", stage=p.stage, topic="docs-offer", blocking=False,
                 text="Your POC is live. Would you like me to write documentation for it?",
                 options=[GUIDE, TECH, BOTH, NONE],
                 context="A user guide uses screenshots of the running app; the technical doc explains how it is built.")
    p.questions.append(q)
    orch.save(p, broadcast=False)
    orch.bus.publish(p.id, "question", question=q.model_dump())


def kinds_for(answer: str) -> set[str]:
    a = answer.lower()
    if a.startswith("no") or "no thanks" in a:
        return set()
    if "both" in a or ("guide" in a and ("how" in a or "tech" in a)):
        return {"guide", "tech"}
    if "tech" in a or "how it works" in a:
        return {"tech"}
    return {"guide"}


async def on_answer(orch: "Orchestrator", p: Project, q: Question) -> None:
    kinds = kinds_for(q.answer or "")
    if not kinds:
        orch.say(p, "No documentation then. Ask me any time if you change your mind.", kind="docs")
        return

    async def write_docs(proj: Project) -> None:
        await generate(orch, proj, kinds)

    orch.run(p.id, write_docs)


async def page_tour(url: str, out_dir: Path) -> list[tuple[str, Path]]:
    """Screenshots of the app's own pages: home, each in-app link (no API routes or downloads), and a phone view."""
    from playwright.async_api import async_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    shots: list[tuple[str, Path]] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            await page.goto(url, wait_until="networkidle", timeout=45000)
            await page.wait_for_timeout(1000)
            title = (await page.title()) or "Home"
            path = out_dir / "01-home.png"
            await page.screenshot(path=str(path))
            shots.append((f"{title} (first screen)", path))
            hrefs: list[str] = []
            for a in await page.locator("a[href]").all():
                h = (await a.get_attribute("href")) or ""
                if (h.startswith("/") and not h.startswith(("/api", "//")) and "download" not in h
                        and await a.get_attribute("download") is None and h not in hrefs and h != "/"):
                    hrefs.append(h)
            for i, h in enumerate(hrefs[:MAX_PAGES - 2], start=2):
                try:
                    await page.goto(url.rstrip("/") + h, wait_until="networkidle", timeout=30000)
                    await page.wait_for_timeout(800)
                except Exception as e:  # a link that downloads or fails: skip it, keep the tour going
                    log.info("docs tour skipped %s: %s", h, str(e)[:120])
                    continue
                name = re.sub(r"[^a-z0-9]+", "-", h.strip("/").lower()).strip("-") or "page"
                path = out_dir / f"{i:02d}-{name}.png"
                await page.screenshot(path=str(path))
                shots.append((h.strip("/").replace("-", " ").title() or "Page", path))
            phone = await browser.new_page(viewport={"width": 390, "height": 844})
            await phone.goto(url, wait_until="networkidle", timeout=45000)
            path = out_dir / f"{len(shots) + 1:02d}-phone.png"
            await phone.screenshot(path=str(path))
            shots.append(("On a phone", path))
        finally:
            await browser.close()
    return shots


def _context(orch: "Orchestrator", p: Project, ws: Workspace) -> str:
    plan = p.plan or {}
    integ = plan.get("integration") or {}
    return (f"## Brief\n{json.dumps(p.brief.model_dump() if p.brief else {})[:3000]}\n\n"
            f"## Plan\n{plan.get('summary', '')}\nStack: {json.dumps(plan.get('stack', {}))}\n"
            f"Architecture: {json.dumps(plan.get('architecture', []))[:2000]}\nUI: {json.dumps(plan.get('ui'))[:1500]}\n\n"
            f"## Contracts\n{acceptance.contracts_markdown(plan.get('contracts') or {})[:6000]}\n\n"
            f"## Files\n{json.dumps(ws.tree())[:4000]}\n\n"
            f"## Build checks\n{integ.get('summary', 'not run')}\n"
            f"## Deployed at\n{(p.deployment or {}).get('url', 'not deployed')}")


def _strip_fences(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", t, re.S)
    return m.group(1) if m else t


async def generate(orch: "Orchestrator", p: Project, kinds: set[str]) -> dict[str, Path]:
    ws = Workspace(orch.store.workspace(p.id))
    docs = ws.root / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    url = (p.deployment or {}).get("url") if (p.deployment or {}).get("status") == "running" else None
    written: dict[str, Path] = {}
    ctx = _context(orch, p, ws)
    if "guide" in kinds:
        orch.status(p, "Writing the user guide: taking screenshots of the running app...")
        shots: list[tuple[str, Path]] = []
        if url:
            try:
                shots = await page_tour(url, docs / "screenshots")
            except Exception as e:  # no browser or app not answering: the guide is written without images
                log.warning("docs screenshots failed: %s", e)
        listing = "\n".join(f"- screenshots/{path.name}: {name}" for name, path in shots) or "(no screenshots available)"
        content: list[dict[str, Any]] = [{"type": "text", "text": f"{ctx}\n\n## Screenshots\n{listing}\n\nWrite the guide."}]
        if orch.llm.supports_vision("vision"):
            content += [image_part(path) for _, path in shots]
        res = await orch.llm.chat("vision", [{"role": "system", "content": GUIDE_PROMPT},
                                             {"role": "user", "content": content}], purpose="docs:guide")
        written["guide"] = _save(docs, "USER_GUIDE", _strip_fences(res.content), f"{p.name}: user guide")
    if "tech" in kinds:
        orch.status(p, "Writing how it works...")
        res = await orch.llm.chat("orchestrator", [{"role": "system", "content": TECH_PROMPT},
                                                   {"role": "user", "content": ctx}], purpose="docs:tech")
        written["tech"] = _save(docs, "HOW_IT_WORKS", _strip_fences(res.content), f"{p.name}: how it works")
    base = f"/api/projects/{p.id}/files/workspace/docs"
    links = " · ".join(f"[{'User guide' if k == 'guide' else 'How it works'}]({base}/{f.stem}.html)"
                       for k, f in written.items())
    orch.say(p, f"**Documentation is ready**: {links}. The Markdown versions are in the POC's `docs/` folder.",
             kind="docs")
    orch.status(p, "Documentation written.")
    return written


def _save(docs: Path, stem: str, md: str, title: str) -> Path:
    (docs / f"{stem}.md").write_text(md + "\n", encoding="utf-8")
    (docs / f"{stem}.html").write_text(md_to_html(md, title), encoding="utf-8")
    return docs / f"{stem}.md"


# ---------- a small, safe Markdown -> HTML renderer (everything escaped; only safe URLs) ----------

SAFE_LINK = re.compile(r"^(https?://|/|#|[a-zA-Z0-9_./-]+$)")
SAFE_IMG = re.compile(r"^screenshots/[a-zA-Z0-9_.-]+\.png$")
LIST_ITEM = re.compile(r"^\s*([-*]|\d+\.)\s+")


def _inline(text: str) -> str:
    out, last = [], 0
    for m in re.finditer(r"!\[([^\]]*)\]\(([^)\s]+)\)|\[([^\]]+)\]\(([^)\s]+)\)|`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*", text):
        out.append(html.escape(text[last:m.start()]))
        alt, src, label, href, code, bold, it = m.groups()
        if src is not None:
            out.append(f'<img src="{html.escape(src)}" alt="{html.escape(alt)}">' if SAFE_IMG.match(src)
                       else html.escape(m.group(0)))
        elif href is not None:
            ok = SAFE_LINK.match(href) and not href.lower().startswith("javascript")
            out.append(f'<a href="{html.escape(href)}">{html.escape(label)}</a>' if ok else html.escape(label))
        elif code is not None:
            out.append(f"<code>{html.escape(code)}</code>")
        elif bold is not None:
            out.append(f"<strong>{html.escape(bold)}</strong>")
        else:
            out.append(f"<em>{html.escape(it)}</em>")
        last = m.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def md_to_html(md: str, title: str) -> str:
    body, lines, i, para = [], md.splitlines(), 0, []

    def flush() -> None:
        if para:
            body.append(f"<p>{_inline(' '.join(para))}</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            flush()
            code = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            body.append(f"<pre><code>{html.escape(chr(10).join(code))}</code></pre>")
        elif m := re.match(r"^(#{1,4})\s+(.*)", line):
            flush()
            n = len(m.group(1))
            body.append(f"<h{n}>{_inline(m.group(2))}</h{n}>")
        elif re.match(r"^\s*([-*]|\d+\.)\s+", line):
            flush()
            tag = "ol" if re.match(r"^\s*\d+\.", line) else "ul"
            items = []
            while i < len(lines) and LIST_ITEM.match(lines[i]):
                items.append("<li>" + _inline(LIST_ITEM.sub("", lines[i])) + "</li>")
                i += 1
            body.append(f"<{tag}>{''.join(items)}</{tag}>")
            continue
        elif not line.strip():
            flush()
        else:
            para.append(line.strip())
        i += 1
    flush()
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, "
            f"initial-scale=1'><title>{html.escape(title)}</title><style>body{{font:16px/1.6 system-ui,sans-serif;"
            f"max-width:860px;margin:32px auto;padding:0 16px;color:#1f2430}}img{{max-width:100%;border:1px solid #e3e6ee;"
            f"border-radius:10px;margin:8px 0}}code,pre{{background:#f4f6fa;border-radius:6px}}pre{{padding:12px;"
            f"overflow:auto}}code{{padding:1px 5px}}h1,h2,h3{{line-height:1.25}}</style></head><body>"
            + "".join(body) + "</body></html>")
