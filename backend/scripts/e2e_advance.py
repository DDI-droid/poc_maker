"""Live check: push a project past clarify ("go ahead") and watch the later stages run.

usage: e2e_advance.py <project_id> [until_stage] [timeout_s]
"""

import json
import sys
import time

import httpx

BASE = "http://127.0.0.1:8900"
pid = sys.argv[1]
until = sys.argv[2] if len(sys.argv) > 2 else "plan"
timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 900
c = httpx.Client(base_url=BASE, timeout=60)
p = c.get(f"/api/projects/{pid}").json()
if p["stage"] in ("intake", "clarify"):
    c.post(f"/api/projects/{pid}/messages", data={"text": "1. A concise text summary\n3. A simple web app\nGo ahead with your best assumptions."})
t, last = time.time(), ""
while time.time() - t < timeout:
    p = c.get(f"/api/projects/{pid}").json()
    line = f"{p['stage']:8} busy={p['busy']} runs={len(p['runs'])} | {p['status_line']}"
    if line != last:
        print(f"[{time.time() - t:6.1f}s] {line}", flush=True)
        last = line
    if (p["stage"] == until and not p["busy"]) or (not p["busy"] and p["stage"] not in ("intake", "clarify", "survey")):
        break
    if not p["busy"] and p.get("error"):
        break
    time.sleep(2)
for r in p["runs"]:
    print(f"  run {r['stage']}#{r['round']} {r['name']:40} {r['status']:8} steps={r['steps']}")
print("survey:", json.dumps(p.get("survey"), indent=1)[:3000])
print("last message:", p["messages"][-1]["content"][:1200])
print("error:", p.get("error"))
