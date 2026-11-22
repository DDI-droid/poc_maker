"""Visual checks of a built POC: unstyled CSS classes (deterministic) and a screenshot design review (vision model).

`unstyled_classes` compares the class names the React sources use with the selectors the CSS files define. Parallel
agents that don't share a class vocabulary produce pages where most elements fall back to browser defaults; the
build compiles fine, so only this kind of check catches it.

`screenshots` boots nothing itself: give it the URL of a running app. It uses Playwright with the local Google Chrome
(or Playwright's bundled Chromium) and returns desktop full-page + mobile above-the-fold PNGs.

`review` sends the screenshots to the vision role with a strict product-design rubric and returns
{"score": 1-10, "verdict": "pass|fix", "first_impression": ..., "issues": [...]}.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .llm import image_part

if TYPE_CHECKING:
    from .llm import LLM

log = logging.getLogger(__name__)

CLASS_ATTR = re.compile(r"className\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|\{\s*`([^`]*)`\s*\}|\{\s*[\"']([^\"']*)[\"']\s*\})")
CSS_CLASS = re.compile(r"\.(-?[_a-zA-Z][\w-]*)")
UTILITY_FRAMEWORKS = ("tailwindcss", "unocss", "@chakra-ui", "@mui/material", "styled-components", "@emotion")

PASS_SCORE = 7

REVIEW = """You are a demanding senior product designer reviewing screenshots of a proof-of-concept web app before
it is shown to a client. Screenshot 1 is the desktop page (1440px wide, full page); screenshot 2 is the mobile view
(390px wide, first screen). Judge what a first-time user sees:

1. Clarity at first glance: is it obvious what the app is and what to do first? One clear primary action?
2. Layout and structure: a real layout (header/nav, content areas, grid/columns where sensible, consistent max width)
   versus elements stacked down the page with browser-default styling.
3. Visual hierarchy: headings vs body vs metadata; important numbers stand out; related things are grouped.
4. Navigation: can the user find and move between the app's main parts?
5. Spacing and alignment: consistent padding/margins, aligned edges, nothing glued together (e.g. "LabelValue").
6. Readability: contrast, invisible or clipped text, white-on-white or empty-looking buttons, tiny text.
7. Clutter: repeated taglines, marketing copy in a tool, redundant disclaimers, noise that hides the content.
8. Correctness of what is shown: chart axes and labels, numbers, dates, empty/placeholder content.
9. Mobile: usable at 390px without overflow or cramped controls.

Scoring (be strict): 1-3 = broken or mostly unstyled; 4-5 = works but amateur/cluttered; 6 = decent with clear flaws;
7 = clean, modern, a client would accept it; 8-9 = genuinely polished. verdict "pass" only if score >= 7 and there
are no critical issues.
Each issue must be specific enough for an engineer who cannot see the screenshots to fix it: say where it is, what
is wrong, and the concrete fix (layout, CSS, copy to remove).
JSON: {"score": <1-10>, "verdict": "pass|fix", "first_impression": "<one sentence: what a user understands in 5s>",
"issues": [{"severity": "critical|major|minor", "where": "...", "problem": "...", "fix": "..."}]}"""


# ---------- deterministic: class names used but never styled ----------

def unstyled_classes(frontend: Path) -> dict[str, Any] | None:
    """Classes used in frontend/src/**/*.tsx|jsx that no CSS file in frontend/ defines.

    Returns None when the check doesn't apply (no sources, or a utility/CSS-in-JS framework is in use)."""
    src = frontend / "src"
    if not src.is_dir():
        return None
    pkg = frontend / "package.json"
    if pkg.exists() and any(f in pkg.read_text(encoding="utf-8") for f in UTILITY_FRAMEWORKS):
        return None
    defined: set[str] = set()
    for css in [*src.rglob("*.css"), *src.rglob("*.scss"), *frontend.glob("*.css")]:
        if "node_modules" in css.parts:
            continue
        text = re.sub(r"/\*.*?\*/", "", css.read_text(errors="replace", encoding="utf-8"), flags=re.S)
        text = re.sub(r"url\([^)]*\)", "", text)  # skip file names inside url(...)
        defined |= set(CSS_CLASS.findall(text))
    used: dict[str, set[str]] = {}
    for f in [*src.rglob("*.tsx"), *src.rglob("*.jsx")]:
        if "node_modules" in f.parts:
            continue
        for groups in CLASS_ATTR.findall(f.read_text(errors="replace", encoding="utf-8")):
            for value in groups:
                value = re.sub(r"\$\{[^}]*\}", " ", value)  # drop template expressions
                for cls in value.split():
                    if re.fullmatch(r"-?[_a-zA-Z][\w-]*", cls):
                        used.setdefault(cls, set()).add(f.relative_to(frontend).as_posix())
    if not used:
        return None
    missing = {c: sorted(fs) for c, fs in used.items() if c not in defined}
    return {"used": len(used), "defined": len(defined), "missing": missing}


def unstyled_check(frontend: Path) -> dict[str, Any] | None:
    """Build check entry, or None when not applicable. Fails when more than a handful of classes are unstyled."""
    r = unstyled_classes(frontend)
    if r is None:
        return None
    missing = r["missing"]
    ok = len(missing) <= max(3, r["used"] // 10)
    by_file: dict[str, list[str]] = {}
    for cls, files in missing.items():
        for f in files:
            by_file.setdefault(f, []).append(cls)
    lines = [f"{len(missing)} of {r['used']} CSS classes used in the components are not defined in any CSS file "
             f"(those elements render with browser defaults)."]
    lines += [f"{f}: {', '.join(sorted(cs)[:40])}" for f, cs in sorted(by_file.items())]
    lines.append("Fix: style every class in the CSS file that belongs to the component (or the shared theme), "
                 "using the theme's variables; remove classes that are not needed.")
    return {"name": "ui styles", "cmd": "(class names used in frontend/src vs selectors in its CSS files)", "ok": ok,
            "output": "\n".join(lines)}


# ---------- screenshots ----------

async def screenshots(url: str, out_dir: Path, prefix: str) -> tuple[list[Path], list[str]]:
    """Desktop full page (height capped) + mobile first screen. Returns (paths, console errors)."""
    from playwright.async_api import async_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    errors: list[str] = []
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = await pw.chromium.launch(headless=True)  # Playwright's bundled Chromium
        try:
            for name, vp, full in (("desktop", {"width": 1440, "height": 900}, True),
                                   ("mobile", {"width": 390, "height": 844}, False)):
                page = await browser.new_page(viewport=vp)
                page.on("console", lambda m: m.type == "error" and errors.append(m.text[:300]))
                page.on("pageerror", lambda e: errors.append(str(e)[:300]))
                await page.goto(url, wait_until="networkidle", timeout=45000)
                await page.wait_for_timeout(1500)  # charts / fetches settle
                path = out_dir / f"{prefix}-{name}.png"
                if full:
                    height = min(int(await page.evaluate("document.documentElement.scrollHeight")), 3200)
                    await page.screenshot(path=str(path), full_page=True,
                                          clip={"x": 0, "y": 0, "width": vp["width"], "height": max(height, vp["height"])})
                else:
                    await page.screenshot(path=str(path))
                paths.append(path)
                await page.close()
        finally:
            await browser.close()
    return paths, errors


async def review(llm: "LLM", brief: dict[str, Any], plan_ui: Any, shots: list[Path], console: list[str]) -> dict[str, Any]:
    from .llm import parse_json

    content: list[dict[str, Any]] = [{"type": "text", "text": (
        f"## Product brief\n{json.dumps(brief)[:2500]}\n\n## Intended UI (from the plan)\n{json.dumps(plan_ui)[:1500]}\n\n"
        + (f"## Browser console errors\n" + "\n".join(console[:10]) + "\n\n" if console else "")
        + "Review the screenshots that follow and reply with the JSON only.")}]
    content += [image_part(p, "image/png") for p in shots]
    messages = [{"role": "system", "content": REVIEW + "\n\nReply with a single JSON object only."},
                {"role": "user", "content": content}]
    res = await llm.chat("vision", messages, json_mode=True, purpose="develop:ui-review")
    out = parse_json(res.content)
    try:
        score = float(out.get("score", 0))
    except (TypeError, ValueError):
        score = 0.0
    issues = [i for i in out.get("issues", []) if isinstance(i, dict)]
    critical = any(str(i.get("severity", "")).lower() == "critical" for i in issues)
    out["score"] = score
    out["issues"] = issues
    out["verdict"] = "pass" if score >= PASS_SCORE and not critical else "fix"
    return out
