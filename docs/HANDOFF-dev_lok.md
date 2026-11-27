# Handoff: `dev_lok` branch

> Status update: review fixes and gaps 1-4 are addressed on `dev_lok-fixes`; see `HANDOFF-dev_lok-fixes.md`.

What changed on this branch, what was verified, and what is left. Tests: `cd backend && uv run pytest` (27 pass).

## What changed

| Area | Change | Where |
|---|---|---|
| Models | All roles on OpenAI `gpt-6-luna`. Per-role `token_param` (`max_completion_tokens`), `temperature: null`, and `tool_extra_body` (reasoning `high` on plain calls, `none` on tool calls, since chat completions rejects tools + reasoning). `.env` keys are now loaded (before, keys in `.env` never reached the client). | `models.yaml`, `config.py`, `llm.py` |
| Cost audit | Every call (ok, HTTP error, timeout, unusable reply) is logged with project/stage/agent/round/step/purpose and the billing split (uncached input, cache write, cached, output incl. reasoning). Prices in `pricing.yaml`, verified by the project owner on 2026-11-19. Report and CSV via `scripts/cost_report.py`. Not exposed in the UI by design. | `costs.py`, `pricing.yaml`, `scripts/cost_report.py` |
| GitHub | `github_enabled` switch, off by default: no GitHub tools, sources or base cloning. | `config.py`, `research.py`, `stages/survey.py` |
| UI quality | Build check that fails on CSS classes used in components but never styled. Screenshot design review after the build: Playwright + Chrome take desktop/mobile shots, the vision role scores them, and below 7/10 a `ui-fixer` agent fixes the issues (up to 2 rounds). Planner and coder prompts now include a UI spec, per-component CSS, a theme file and concrete design rules. | `visual.py`, `stages/develop.py`, `stages/plan.py` |
| Duplicate tasks | `_absorb` skips new tasks that repeat an existing title or touch files of unfinished tasks. This was costing about 25% of develop spend and causing file-ownership fights. | `stages/develop.py` |
| Zip uploads | Safe unpacking (junk, path tricks, encrypted entries and zip bombs are skipped; nested zips one level deep), per-file ingestion, full text in `text/` sidecars, a digest budget for many files. User files are copied into the POC's `data/uploads/` with `INDEX.md`; planner and coders get a file index. The UI shows one chip per zip and groups its files in the Files tab. | `ingest.py`, `orchestrator.py`, `api.py`, `stages/develop.py`, `SidePanel.tsx` |
| POC keys | POCs never receive PoC Studio's keys. Needed keys (from the plan's `secrets` and a code scan) raise a non-blocking "submit now or later" question; values go to `data/secrets/<pid>.json` (600), are refused as free-text answers, and are injected only into that POC. The Deploy tab has a Keys panel, and saving a key redeploys. Deployed POCs bind to 127.0.0.1, and the process runner gets a clean env. | `secrets.py`, `stages/deploy.py`, `api.py`, `Notifications.tsx`, `DeployView.tsx` |
| API | Unknown `/api/*` paths return a JSON 404 instead of the SPA HTML. | `api.py` |

## Verified

- Full pipeline on OpenAI from idea to Docker deploy: "TickerWatch", about 10 minutes, $0.072. That run predates the UI review; its UI was what prompted the visual checks.
- The design review scored that UI 4/10, matching the owner's view. Its critique is specific and actionable.
- Zip test pack (`POC_Invoice_Tracker_Test_Pack.zip`): all 13 files read (PDF text, wireframes and video keyframes via vision, CSV, notes). The build reached UI review 6 → 6 → 8/10 and deployed.

## Not done / known gaps (priority order)

1. **No feature testing in the pipeline.** The invoice POC above passed every build check and still failed at its first user action (extract → 500). It had 12 functional bugs: cross-agent interface mismatches (text vs path, `vendor_gstin`/`gstin`, `grand_total`/`total`, `validation` object vs list), wrong tax parsing, flag names not matching the brief, and an unreachable Approve button. These were fixed **by hand** in that project's workspace, which is under git-ignored `data/`. Proposed stage: a tester agent writes acceptance tests from the brief and the user's files (API tests against a throwaway DB, plus a Playwright click-through of the main flows); `verify()` runs them; failures go to the integrator before deploy. A reference implementation of both test kinds exists for the invoice POC (`data/projects/poc_8e8dcfd592/workspace/tests/test_acceptance.py`, 30 checks, and a Playwright script with 28 checks); copy them out if useful.
2. **Cross-agent contracts.** Parallel agents publish `interfaces` only after finishing, so a consumer written in the same wave guesses names and shapes. Consider a contracts task in wave 0 (API schemas and module signatures) that every later task must follow, checked by the tests above.
3. **Key flow end to end.** Covered by unit/API tests (`test_secrets.py`), but not yet exercised through a full pipeline run and the UI.
4. **Agent shell commands are unsandboxed.** They run on the host with only a regex blocklist (`workspace.py`).
5. **Coding agents run without reasoning** (gpt-6-luna tools restriction). Moving the agent loop to the Responses API would allow reasoning with tools.
6. Survey: the DPA connector is still a dummy, Sutradhar is unconfigured, and GitHub research is unfinished (off).
7. `.omas/` status pages are stale (only the 2026-11-17 setup).
