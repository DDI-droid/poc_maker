"""Render the plan as a short manim animation (architecture, then task waves with dependency arrows).

Optional: needs `uv sync --extra viz` plus system libs (ffmpeg, cairo, pango). Uses Text only (no LaTeX).
Returns the mp4 path relative to the project dir, or None when manim is unavailable.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from typing import Any

SCENE = r'''
import json
from manim import *

DATA = json.loads(open(__file__.replace("scene.py", "plan.json")).read())
AREA = {"frontend": "#7c5cff", "backend": "#22d3ee", "data": "#34d399", "ai": "#f472b6", "infra": "#fbbf24", "docs": "#94a3b8"}

def short(s, n=22):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"

class PlanScene(Scene):
    def construct(self):
        self.camera.background_color = "#0b0d12"
        title = Text(short(DATA["title"], 40), font_size=40, weight=BOLD).set_color_by_gradient("#7c5cff", "#22d3ee")
        sub = Text(short(DATA.get("summary", ""), 90), font_size=18, color="#8b93a7").next_to(title, DOWN)
        self.play(Write(title), FadeIn(sub, shift=UP * 0.2), run_time=1.2)
        self.wait(0.6)
        self.play(FadeOut(sub), title.animate.scale(0.6).to_edge(UP))

        # Architecture strip
        arch = DATA.get("architecture", [])[:6]
        if arch:
            boxes = VGroup(*[
                VGroup(
                    RoundedRectangle(corner_radius=0.15, width=2.2, height=0.9, stroke_color=AREA.get(a.get("kind"), "#94a3b8"), fill_color="#141823", fill_opacity=1),
                    Text(short(a.get("name", ""), 16), font_size=16),
                ) for a in arch
            ]).arrange(RIGHT, buff=0.3).scale_to_fit_width(min(12.5, 2.5 * len(arch)))
            boxes.next_to(title, DOWN, buff=0.5)
            self.play(LaggedStart(*[GrowFromCenter(b) for b in boxes], lag_ratio=0.15), run_time=1.4)
            self.wait(0.8)
            self.play(FadeOut(boxes))

        # Task graph: one column per wave
        tasks = DATA["tasks"]
        waves = max([t["wave"] for t in tasks] + [0]) + 1
        nodes = {}
        cols = []
        for w in range(waves):
            col = [t for t in tasks if t["wave"] == w]
            group = VGroup()
            for t in col:
                color = AREA.get(t.get("area"), "#94a3b8")
                box = RoundedRectangle(corner_radius=0.12, width=2.6, height=0.62, stroke_color=color, stroke_width=2.5, fill_color="#141823", fill_opacity=1)
                label = Text(short(t["title"]), font_size=14).move_to(box)
                node = VGroup(box, label)
                nodes[t["id"]] = node
                group.add(node)
            group.arrange(DOWN, buff=0.25)
            cols.append(group)
        graph = VGroup(*cols).arrange(RIGHT, buff=0.9)
        graph.scale_to_fit_height(min(6.0, graph.height)).scale_to_fit_width(min(13, graph.width))
        graph.next_to(title, DOWN, buff=0.4)
        arrows = VGroup()
        for t in tasks:
            for d in t.get("depends_on", []):
                if d in nodes:
                    arrows.add(Arrow(nodes[d].get_right(), nodes[t["id"]].get_left(), buff=0.05, stroke_width=2, color="#2f3648", max_tip_length_to_length_ratio=0.08))
        for w, col in enumerate(cols):
            label = Text(f"wave {w + 1}", font_size=14, color="#8b93a7").next_to(col, UP, buff=0.15)
            self.play(LaggedStart(*[FadeIn(n, shift=RIGHT * 0.2) for n in col], lag_ratio=0.1), FadeIn(label), run_time=0.8)
        self.play(Create(arrows), run_time=1.2)
        # Sweep: waves light up in order, as the build will run them
        for col in cols:
            self.play(*[n[0].animate.set_fill("#2a2350", opacity=1) for n in col], run_time=0.4)
        done = Text("ready to build", font_size=22, color="#34d399").to_edge(DOWN)
        self.play(FadeIn(done, shift=UP * 0.2))
        self.wait(1.2)
'''


def manim_available() -> bool:
    return importlib.util.find_spec("manim") is not None and shutil.which("ffmpeg") is not None


async def render_plan_animation(project_dir: Path, plan: dict[str, Any], title: str) -> str | None:
    if not manim_available() or not plan.get("tasks"):
        return None
    work = project_dir / "plan_render"
    work.mkdir(exist_ok=True)
    data = {"title": title, "summary": plan.get("summary", ""), "architecture": plan.get("architecture", []),
            "tasks": [{k: t.get(k) for k in ("id", "title", "area", "wave", "depends_on")} for t in plan["tasks"]]}
    (work / "plan.json").write_text(json.dumps(data), encoding="utf-8")
    (work / "scene.py").write_text(SCENE, encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "manim", "render", "-ql", "--format", "mp4", "--media_dir", str(work / "media"),
        "-o", "plan", str(work / "scene.py"), "PlanScene",
        cwd=work, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(out.decode(errors="replace")[-800:])
    mp4 = next((work / "media").rglob("plan.mp4"), None)
    if not mp4:
        raise RuntimeError("manim finished without producing plan.mp4")
    final = project_dir / "plan.mp4"
    shutil.copy(mp4, final)
    return final.relative_to(project_dir).as_posix()
