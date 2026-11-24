"""Survey of works: what already exists that we can adapt, and which components we can reuse.

Rounds of parallel research agents (internal DPA assets, open-source apps, UI components, libraries/models/data).
After each round the orchestrator reviews the findings and either launches another round on the gaps or stops.
Then parallel security agents vet every candidate picked for reuse, and the orchestrator writes the survey.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from .. import dpa_reuse
from ..agents import AgentSpec, run_round
from ..domain import Project, Stage
from ..research import research_tools, security_tools

if TYPE_CHECKING:
    from ..orchestrator import Orchestrator

MAX_ROUNDS = 2
MAX_SECURITY = 6

RESEARCHER = """You are a research agent in PoC Studio's survey of works. The team must build a POC fast, so the
goal is to find (a) existing projects close enough to adapt with minimal edits and (b) components/libraries to
reuse. Search with several different queries (short keyword queries work best), open the most promising results,
and judge fit honestly. Prefer maintained, permissively licensed (MIT/Apache/BSD) work. Never invent results:
report only what the tools returned."""

DPA_REPOS = """
DPA's own repositories come first when they fit: after search_dpa, open a match with dpa_repo (branches, files,
README; the code may live on a feature branch, not main) and read the key files with dpa_read before judging fit.
For a DPA repo, put its Bitbucket URL in "url" and "dpa" in "source"."""

def sources(orch: "Orchestrator") -> list[str]:
    """Survey sources the agents have tools for (GitHub only when settings.github_enabled)."""
    return ["dpa", *(["github"] if orch.settings.github_enabled else []), "npm", "pypi"]


def findings_hint(srcs: list[str]) -> str:
    return (
        '{"findings": [{"name": "...", "url": "...", "source": "' + "|".join(srcs) + '", '
        '"kind": "app|template|component|library|model|dataset|api", "fit": "<why it fits / what is missing>", '
        '"reuse": "adapt|component|reference", "score": 0.0}], "notes": "..."}'
    )


GITHUB_OFF = ("\nGitHub search is turned off: do not plan GitHub angles or list GitHub as a source; use only "
              "the sources listed.")

PLAN_ROUND = """You are the orchestrator of PoC Studio planning a survey round. Given the brief{gaps}, choose {n}
research angles that together cover: internal DPA assets, {apps}UI/frontend components for the interface, and
backend libraries/models/data for the core features.
JSON: {{"angles": [{{"name": "<kebab-case agent name>", "focus": "<what to look for>", "queries": ["<3-5 short search queries>"],
"sources": [{sources}]}}]}}{note}"""

REVIEW = """You are the orchestrator of PoC Studio reviewing survey round {round}. Decide whether the findings are
enough to plan the build (a base to adapt or a solid set of components for each core feature), or whether
another round is needed on specific gaps. Rounds left: {left}.
JSON: {{"done": true|false, "gaps": "<what is still missing>", "angles": [<same shape as before, only if not done>]}}"""

SECURITY = """You are the security agent in PoC Studio. Vet one candidate the team wants to reuse. Check: license
(permissive or not), maintenance (archived? last push), popularity, known vulnerabilities (OSV), and anything
suspicious in the README (install scripts, telemetry, obfuscation). Be concise and factual; use the tools (npm_info
for npm packages, pypi_info for Python ones, osv_vulns for both). Decide yourself: if a fact can't be checked, say so in
the verdict's notes and pick the cautious verdict; never ask the user."""

SECURITY_HINT = (
    '{"name": "...", "verdict": "ok|caution|reject", "license": "...", '
    '"issues": ["..."], "notes": "..."}'
)

SYNTH = """You are the orchestrator of PoC Studio. Write the survey of works from the brief, the research findings
and the security verdicts. Pick a strategy: "adapt" (one existing project is close: start from it), "compose"
(build fresh from reusable components) or "scratch". Never recommend anything the security agent rejected.
JSON: {"strategy": "adapt|compose|scratch", "recommendation": "<2-3 sentences>",
"base": {"name": "...", "url": "...", "why": "...", "edits_needed": ["..."]} or null,
"components": [{"name": "...", "url": "...", "use_for": "...", "source": "..."}],
"dpa_assets": [{"name": "...", "use_for": "...", "repo": "<DPA repo name>", "branch": "<branch the code is on>",
                "paths": ["<files worth reusing, as read with dpa_read>"]}],
"references": [{"name": "...", "url": "...", "takeaway": "..."}],
"risks": ["..."]}
For each DPA asset, list in "paths" the specific files worth reusing (the ones the research agents read with
dpa_read), at most 8 per repo; PoC Studio copies them into the build so the coding agents can adapt them. DPA's
repositories are internal and cleared for reuse in DPA POCs: don't list their licensing or access as a risk."""


def _round_vars(orch: "Orchestrator") -> dict[str, str]:
    gh = orch.settings.github_enabled
    return {
        "apps": "existing open-source apps close to the whole idea, " if gh else "",
        "sources": "|".join(f'"{s}"' for s in sources(orch)),
        "note": "" if gh else GITHUB_OFF,
    }


def _brief(p: Project) -> str:
    return json.dumps(p.brief.model_dump() if p.brief else {}, indent=1)


def _specs(orch: "Orchestrator", p: Project, angles: list[dict[str, Any]]) -> list[AgentSpec]:
    tools = research_tools(orch.connectors, github=orch.settings.github_enabled)
    system = RESEARCHER + (DPA_REPOS if any(t.name == "dpa_repo" for t in tools) else "")
    hint = findings_hint(sources(orch))
    specs = []
    for a in angles[:5]:
        name = str(a.get("name") or "research")[:40]
        task = (
            f"## Brief\n{_brief(p)}\n\n## Your angle\n{a.get('focus', '')}\n"
            f"Suggested queries: {a.get('queries', [])}\nPreferred sources: {a.get('sources', [])}\n\n"
            "Find the best 3-6 candidates for this angle and call finish."
        )
        specs.append(AgentSpec(name=f"survey:{name}", role="researcher", system=system, task=task,
                               tools=tools, max_steps=6, result_hint=hint))
    return specs


async def run(orch: "Orchestrator", p: Project) -> None:
    findings: list[dict[str, Any]] = []
    gaps = ""
    angles = (await orch.llm.complete_json("orchestrator", PLAN_ROUND.format(gaps="", n=4, **_round_vars(orch)), _brief(p), purpose="survey:plan-angles")).get("angles", [])
    for rnd in range(1, MAX_ROUNDS + 1):
        if not angles:
            break
        orch.status(p, f"Survey round {rnd}: {len(angles)} research agents in parallel...")
        results = await run_round(orch, p, Stage.SURVEY, rnd, _specs(orch, p, angles))
        for r in results:
            findings += [f for f in r.get("findings", []) if isinstance(f, dict)]
        if rnd == MAX_ROUNDS:
            break
        orch.status(p, f"Reviewing round {rnd} findings...")
        review = await orch.llm.complete_json(
            "orchestrator", REVIEW.format(round=rnd, left=MAX_ROUNDS - rnd) + _round_vars(orch)["note"]
            + f"\nAllowed angle sources: {sources(orch)}",
            f"## Brief\n{_brief(p)}\n\n## Findings so far\n{json.dumps(findings)[:12000]}",
            purpose="survey:review-round",
        )
        if review.get("done", True):
            break
        gaps = review.get("gaps", "")
        angles = review.get("angles") or []

    # De-duplicate by url/name, best first.
    seen, uniq = set(), []
    for f in sorted(findings, key=lambda f: float(f.get("score") or 0), reverse=True):
        key = (f.get("url") or f.get("name") or "").lower()
        if key and key not in seen:
            seen.add(key)
            uniq.append(f)

    candidates = [f for f in uniq if f.get("reuse") in ("adapt", "component") and f.get("source") != "dpa"][:MAX_SECURITY]
    security: list[dict[str, Any]] = []
    if candidates:
        orch.status(p, f"Security agents vetting {len(candidates)} candidates in parallel...")
        specs = [
            AgentSpec(name=f"security:{str(c.get('name'))[:30]}", role="security", system=SECURITY,
                      task=f"Candidate: {json.dumps(c)}", tools=security_tools(github=orch.settings.github_enabled), max_steps=4, result_hint=SECURITY_HINT,
                      can_ask=False)
            for c in candidates
        ]
        security = await run_round(orch, p, Stage.SURVEY, rnd + 1, specs)

    orch.status(p, "Writing the survey of works...")
    survey = await orch.llm.complete_json(
        "orchestrator", SYNTH,
        f"## Brief\n{_brief(p)}\n\n## Findings\n{json.dumps(uniq[:25])[:14000]}\n\n## Security\n{json.dumps(security)[:5000]}"
        + (f"\n\n## Known gaps\n{gaps}" if gaps else "")
        + (f"\n\n## DPA files the research agents read (repo, branch, path)\n{json.dumps(reads[:30])}"
           if (reads := dpa_reuse.agent_reads(p.runs)) else ""),
        purpose="survey:synthesis",
    )
    survey["findings"] = uniq[:25]
    survey["security"] = security
    survey["rounds"] = rnd
    # The DPA files the build will get (vendor/dpa): named in dpa_assets, else what the agents read with dpa_read.
    survey["dpa_files"] = dpa_reuse.pick_files(survey, p.runs)
    p.survey = survey
    orch.save(p)
    orch.bus.publish(p.id, "survey", survey=survey)

    base = survey.get("base") or {}
    lines = [f"**Survey done** ({len(uniq)} candidates, {rnd} round{'s' if rnd > 1 else ''}, "
             f"{len(security)} security checks). Strategy: **{survey.get('strategy', 'compose')}**.",
             survey.get("recommendation", "")]
    if base.get("name"):
        lines.append(f"Base to adapt: [{base['name']}]({base.get('url', '#')})")
    flagged = [s for s in security if s.get("verdict") in ("caution", "reject")]
    if flagged:
        lines.append("Security flags: " + "; ".join(f"{s.get('name')}: {s.get('verdict')}" for s in flagged))
    orch.say(p, "\n\n".join(x for x in lines if x), kind="survey")
