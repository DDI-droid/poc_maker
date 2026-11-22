"""Internal cost audit of LLM usage, from the call ledger (data/audit/llm_calls.jsonl). Not exposed in the UI.

usage:
  uv run python scripts/cost_report.py                      # all projects, summary breakdown
  uv run python scripts/cost_report.py --project poc_abc123 # one project
  uv run python scripts/cost_report.py --calls              # also list every call
  uv run python scripts/cost_report.py --csv audit.csv      # every call as CSV (one row per call)
  uv run python scripts/cost_report.py --since 2026-11-19   # calls on/after a date (local time)

Costs are computed from the recorded token counts with the verified prices in backend/pricing.yaml (so the whole
ledger can be re-priced if prices change). Without verified prices the report shows tokens only.
Failed calls are listed with their billing status: "not_billed" (HTTP error, no usage returned) or "unknown"
(network error / timeout) with a worst-case input-cost estimate from the prompt size.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pocmaker.costs import ledger_path, load_pricing, model_prices, price_tokens  # noqa: E402

TOKEN_KEYS = ("input_uncached", "cache_write", "cached", "output", "reasoning")


def load(path: Path, project: str | None, since: float | None) -> tuple[list[dict], dict[str, list[dict]]]:
    calls, notes = [], defaultdict(list)
    if not path.exists():
        return calls, notes
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if project and e.get("project_id") != project:
            continue
        if since and e.get("ts", 0) < since:
            continue
        (calls.append(e) if e.get("type") == "call" else notes[e.get("call_id")].append(e))
    return calls, notes


def priced(e: dict, pricing: dict) -> tuple[float | None, float]:
    """(cost, worst-case exposure for unknown-billing failures)."""
    prices = model_prices(e.get("model", ""), pricing)
    if e.get("tokens"):
        return (price_tokens(e["tokens"], prices)["cost_usd"] if prices else None), 0.0
    if e.get("billing") == "unknown" and prices:
        return 0.0, e.get("est_prompt_tokens", 0) * prices["standard"]["input"] / 1_000_000
    return 0.0, 0.0


def usd(x: float | None) -> str:
    return "n/a" if x is None else f"${x:,.4f}"


def table(title: str, rows: dict[str, dict], key_name: str) -> None:
    print(f"\n## {title}")
    print(f"{key_name:<44} {'calls':>6} {'failed':>6} {'in(uncached)':>13} {'cache_wr':>10} {'cached':>10} "
          f"{'output':>10} {'(reason)':>10} {'cost':>12}")
    for k, r in sorted(rows.items(), key=lambda kv: -(kv[1]['cost'] or 0)):
        print(f"{k[:44]:<44} {r['calls']:>6} {r['failed']:>6} {r['input_uncached']:>13,} {r['cache_write']:>10,} "
              f"{r['cached']:>10,} {r['output']:>10,} {r['reasoning']:>10,} {usd(r['cost'] if r['priced'] else None):>12}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project")
    ap.add_argument("--since", help="YYYY-MM-DD")
    ap.add_argument("--ledger", type=Path, default=ledger_path())
    ap.add_argument("--calls", action="store_true", help="list every call")
    ap.add_argument("--csv", type=Path, help="write every call to this CSV file")
    a = ap.parse_args()

    since = datetime.strptime(a.since, "%Y-%m-%d").timestamp() if a.since else None
    pricing = load_pricing()
    calls, notes = load(a.ledger, a.project, since)
    if not calls:
        print(f"No calls in {a.ledger}" + (f" for {a.project}" if a.project else ""))
        return

    verified = bool(pricing.get("verified_by"))
    print("# LLM cost audit")
    print(f"ledger: {a.ledger}")
    print(f"prices: backend/pricing.yaml " + (f"verified by {pricing['verified_by']} on {pricing.get('verified_on')}"
                                              if verified else "NOT VERIFIED - tokens only, no dollar amounts"))
    first, last = min(c["ts"] for c in calls), max(c["ts"] for c in calls)
    print(f"period: {datetime.fromtimestamp(first):%Y-%m-%d %H:%M:%S} -> {datetime.fromtimestamp(last):%Y-%m-%d %H:%M:%S}")

    groups: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {
        "calls": 0, "failed": 0, "cost": 0.0, "priced": True, **{k: 0 for k in TOKEN_KEYS}}))
    total = {"cost": 0.0, "exposure": 0.0, "wasted": 0.0, "priced": True}
    rows = []
    # A project is renamed once its brief is written: label it by id with its latest name.
    names = {c["project_id"]: c.get("project_name", "") for c in sorted(calls, key=lambda c: c["ts"]) if c.get("project_id")}
    for c in calls:
        cost, exposure = priced(c, pricing)
        wasted = bool(notes.get(c["call_id"]))
        failed = c.get("status") not in ("ok", "truncated")
        keys = {
            "Project": (f"{c['project_id']} {names.get(c['project_id'], '')}".strip() if c.get("project_id")
                        else "(no project: scripts/tests)"),
            "Stage": c.get("stage", "-"),
            "Stage / agent": f"{c.get('stage', '-')} / {c.get('agent', '(orchestrator)')}",
            "Role / model": f"{c.get('role')} / {c.get('model')}",
            "Purpose": f"{c.get('request', {}).get('purpose', '-')} (effort={c.get('request', {}).get('reasoning_effort')})",
            "Status / billing": f"{c.get('status')} / {c.get('billing')}",
        }
        for g, k in keys.items():
            r = groups[g][k]
            r["calls"] += 1
            r["failed"] += failed
            for t in TOKEN_KEYS:
                r[t] += (c.get("tokens") or {}).get(t, 0)
            if cost is None:
                r["priced"] = False
            else:
                r["cost"] += cost
        if cost is None:
            total["priced"] = False
        else:
            total["cost"] += cost
            if wasted:
                total["wasted"] += cost
        total["exposure"] += exposure
        rows.append((c, cost, exposure, wasted))

    n_failed = sum(1 for c in calls if c.get("status") not in ("ok", "truncated"))
    print(f"\nTOTAL: {len(calls)} calls ({n_failed} failed, {sum(1 for r in rows if r[3])} wasted on unusable replies), "
          f"cost {usd(total['cost'] if total['priced'] else None)}"
          + (f", wasted {usd(total['wasted'])}" if total["priced"] else "")
          + (f", worst-case unknown-billing exposure {usd(total['exposure'])}" if total["exposure"] else ""))
    for g in ("Project", "Stage", "Stage / agent", "Role / model", "Purpose", "Status / billing"):
        table(f"By {g.lower()}", groups[g], g)

    failures = [r for r in rows if r[0].get("status") not in ("ok", "truncated") or r[3]]
    if failures:
        print("\n## Failed or wasted calls")
        for c, cost, exposure, wasted in failures:
            why = c.get("error") or "; ".join(n["note"] for n in notes.get(c["call_id"], []))
            print(f"{datetime.fromtimestamp(c['ts']):%H:%M:%S} {c['call_id']} {c.get('stage', '-')}/{c.get('agent', 'orchestrator')} "
                  f"{c.get('status')} http={c.get('http_status')} billing={c.get('billing')} cost={usd(cost)}"
                  + (f" exposure<={usd(exposure)}" if exposure else "") + f"\n    {str(why)[:300]}")

    if a.calls:
        print("\n## Every call")
        for c, cost, _, wasted in sorted(rows, key=lambda r: r[0]["ts"]):
            t = c.get("tokens") or {}
            print(f"{datetime.fromtimestamp(c['ts']):%H:%M:%S} {c['call_id']} {c.get('stage', '-'):<8} "
                  f"{c.get('agent', 'orchestrator')[:28]:<28} r{c.get('round', '-')} s{c.get('step', '-')} "
                  f"{c.get('request', {}).get('purpose', '-'):<26} {c.get('status'):<9} "
                  f"in={t.get('prompt_tokens', 0):>7,} out={t.get('output', 0):>6,} (reason {t.get('reasoning', 0):>5,}) "
                  f"{usd(cost):>10}{'  WASTED' if wasted else ''}")

    if a.csv:
        fields = ["ts", "time", "call_id", "project_id", "project_name", "stage", "agent", "run_id", "round", "step",
                  "attempt", "role", "provider", "model", "purpose", "reasoning_effort", "tools", "json_mode",
                  "status", "http_status", "billing", "finish_reason", "latency_ms", "prompt_tokens", *TOKEN_KEYS,
                  "cost_usd", "cost_input_uncached", "cost_cache_write", "cost_cached", "cost_output", "long_context",
                  "est_prompt_tokens", "unknown_exposure_usd", "wasted", "response_id", "request_id", "service_tier",
                  "error"]
        with a.csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for c, cost, exposure, wasted in rows:
                t = c.get("tokens") or {}
                prices = model_prices(c.get("model", ""), pricing)
                parts = price_tokens(t, prices) if (t and prices) else {}
                req = c.get("request", {})
                w.writerow({
                    "ts": c["ts"], "time": datetime.fromtimestamp(c["ts"]).isoformat(timespec="seconds"),
                    **{k: c.get(k) for k in ("call_id", "project_id", "project_name", "stage", "agent", "run_id", "round",
                                             "step", "attempt", "role", "provider", "model", "status", "http_status",
                                             "billing", "finish_reason", "latency_ms", "est_prompt_tokens",
                                             "response_id", "request_id", "service_tier")},
                    "purpose": req.get("purpose"), "reasoning_effort": req.get("reasoning_effort"),
                    "tools": req.get("tools"), "json_mode": req.get("json_mode"),
                    "prompt_tokens": t.get("prompt_tokens"), **{k: t.get(k) for k in TOKEN_KEYS},
                    "cost_usd": cost, **{f"cost_{k}": v for k, v in (parts.get("cost_parts") or {}).items()},
                    "long_context": parts.get("long_context"), "unknown_exposure_usd": exposure or None,
                    "wasted": wasted, "error": (c.get("error") or "")[:300],
                })
        print(f"\nCSV written: {a.csv}")


if __name__ == "__main__":
    main()
