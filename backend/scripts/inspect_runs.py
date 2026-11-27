"""Print a project's agent runs (optionally one stage) from its project.json. usage: inspect_runs.py <pid> [stage]"""

import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2] / "data" / "projects" / sys.argv[1]
p = json.loads((root / "project.json").read_text(encoding="utf-8"))
stage = sys.argv[2] if len(sys.argv) > 2 else None
for r in p["runs"]:
    if stage and r["stage"] != stage:
        continue
    print(f"{r['stage']}#{r['round']} {r['name']} {r['status']} steps={r['steps']}\n   {r['output'][:400]!r}")
