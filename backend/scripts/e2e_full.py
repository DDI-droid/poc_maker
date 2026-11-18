"""Full live run on a fresh project: idea -> clarify -> go ahead -> survey -> plan -> build -> deploy.

usage: e2e_full.py ["idea text"] [timeout_s]
"""

import json
import sys
import time

import httpx

IDEA = sys.argv[1] if len(sys.argv) > 1 else (
    "A simple stock watchlist app: add tickers, see a price chart and a one-line AI summary per stock."
)
TIMEOUT = float(sys.argv[2]) if len(sys.argv) > 2 else 7200
c = httpx.Client(base_url="http://127.0.0.1:8900", timeout=60)


def wait(pid: str, done, label: str):
    t, last = time.time(), ""
    while time.time() - t < TIMEOUT:
        p = c.get(f"/api/projects/{pid}").json()
        line = f"{p['stage']} | {p['status_line']}"
        if line != last:
            print(f"[{label} {time.time() - t:6.0f}s] {line}", flush=True)
            last = line
        for q in p["questions"]:  # auto-answer agent questions so the run never stalls
            if q["answer"] is None:
                ans = q["options"][0] if q["options"] else "Use your best judgement."
                print(f"   answering {q['asked_by']}: {q['text'][:100]} -> {ans}", flush=True)
                c.post(f"/api/projects/{pid}/questions/{q['id']}/answer", json={"answer": ans})
        if done(p):
            return p
        time.sleep(3)
    return p


pid = c.post("/api/projects", json={}).json()["id"]
print("project", pid, flush=True)
c.post(f"/api/projects/{pid}/messages", data={"text": IDEA})
p = wait(pid, lambda p: not p["busy"] and any(m["role"] == "assistant" for m in p["messages"]), "clarify")
print("ORCH:", p["messages"][-1]["content"][:600], flush=True)
c.post(f"/api/projects/{pid}/messages", data={"text": "Go ahead with your best assumptions."})
time.sleep(3)
p = wait(pid, lambda p: not p["busy"] and p["stage"] not in ("intake", "clarify"), "pipeline")

pl = p.get("plan") or {}
print("\nBRIEF:", json.dumps(p.get("brief"))[:600])
print("SURVEY strategy:", (p.get("survey") or {}).get("strategy"), "|", (p.get("survey") or {}).get("recommendation"))
print("PLAN:", pl.get("summary"), "| waves:", pl.get("waves"))
for t in pl.get("tasks", []):
    print(f"  w{t.get('wave')} {t['id']:4} [{t.get('area')}] {t.get('status'):8} att={t.get('attempts', 1)} {t.get('title')} {t.get('files')}")
integ = pl.get("integration") or {}
print("VERIFY:", integ.get("status"), integ.get("summary"))
for r in integ.get("remaining", []):
    print("   ✗", r[:400])
print("DEPLOY:", json.dumps(p.get("deployment"))[:600])
for m in p["messages"][-3:]:
    print("MSG:", m["content"][:500])
print("PID", pid)
