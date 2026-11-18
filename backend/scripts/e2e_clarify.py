"""Live check against a running backend: create a project, send an idea + a file, print the orchestrator's reply."""

import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8900"
c = httpx.Client(base_url=BASE, timeout=60)
pid = c.post("/api/projects", json={}).json()["id"]
print("project", pid)
note = b"Team: equity research. Pain: analysts read 40-page broker PDFs to find target-price changes."
c.post(f"/api/projects/{pid}/messages", data={"text": "I want a tool that summarises broker research reports."},
       files=[("files", ("notes.txt", note, "text/plain"))])
t = time.time()
while time.time() - t < 240:
    p = c.get(f"/api/projects/{pid}").json()
    if not p["busy"] and any(m["role"] == "assistant" for m in p["messages"]):
        break
    time.sleep(1)
print(f"after {time.time() - t:.1f}s stage={p['stage']}")
for m in p["messages"]:
    print(f"--- {m['role']}: {m['content'][:800]}")
    if m["meta"].get("questions"):
        print("    options:", [q["options"] for q in m["meta"]["questions"]])
print("PID", pid)
