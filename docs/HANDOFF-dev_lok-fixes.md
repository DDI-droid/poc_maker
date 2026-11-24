# Handoff: `dev_lok-fixes` branch

Builds on `dev_lok` (see `HANDOFF-dev_lok.md`). Fixes the findings of a code review of `dev_lok`, closes gaps 1, 2
and 4 of its list, and covers gap 3 offline. Tests: `cd backend && uv run pytest` (52 pass, 1 skipped where a
platform tool is missing), on native Windows, on WSL without bubblewrap, and on WSL with bubblewrap.

**Update 2026-11-24:** live runs on box1 are summarised in the next section. The original note follows: nothing on this branch had been run against a live model (no API key on the machine it was written on). Every
claim below is backed by offline tests with a faked model, not by a pipeline run.

## Status 2026-11-24 (live runs on box1, DPA LAN, Docker + bubblewrap + Playwright)

| Run | Model | Result |
|---|---|---|
| Build 1 (invoice pack) | on-prem mimo | 3/7 tasks on 23 Nov (agents ran out of steps) → fixes below → retried: deployed. Flags partly wrong, API shape mismatch; the acceptance tests caught both, the integrator didn't fix them |
| Build 3 (invoice pack + AI "explain flags") | OpenAI gpt-6-luna | **Live in 17 min, 201 calls, $0.11.** 10/10 tasks, every build check, API acceptance 11/11, UI flows 5/6; flags correct; design review 6/10; model choice → Sutradhar |

Found live and fixed (each with a test that fails on the old code): sandbox hid toolchains in `~/.local/opt`;
no retry on dropped model connections; clarify offered stacks/models the build can't honour; coding agents spent
their steps reading and pip-installing, looped on repeated reads up to a 468k-token context, and couldn't count a
folder as written; no `requirements.txt` owner (backend never installed); broken builds and failed deploys shown as
live; Docker images shipped agents' test databases (`**/` patterns); security agents asked the user for npm data;
the PoC Studio chat blanked the page in current Chrome after a new message.

Added: self-repair passes before deploy (a build that still fails is not deployed); every change request planned into
parallel tasks with contract updates; POC model choice in chat (Sutradhar / OpenAI / other, then model, then key);
login + shared POCs + personal agent tokens (`POCMAKER_AUTH_REQUIRED`); documentation offer after the first deploy
(user guide from screenshots + how it works); DPA connector on Bitbucket (2 allowlisted repos, all branches) and
publishing each POC to Bitbucket (repo + main, branch + PR per change, merge from chat). README lists the switches.

Live-tested since: the Bitbucket connector (reads `healthcare_portal` and `social_listening`, refuses others) and
publishing (repo + main, change branch + PR, merge from chat); login and sharing in a browser on box1.

## Evening 24 Nov: UI remake, voice input, pre-demo review

- **UI**: Discord-style layout and colours. Each POC is a `#channel`, with a server rail, a channel list, message
  rows grouped by author, and APP/AGENT tags. The channel list and the details panel both collapse (the setting is
  remembered per browser). The message box grows with the text up to half the window, then scrolls with a slim
  scrollbar. The duplicate "Describe the POC…" hint is gone from the stage bar.
- **Voice input**: a mic button in the composer posts the recording to `POST /api/transcribe` (the `transcribe` role in
  `models.yaml`, `gpt-4o-transcribe`). The text goes in at the cursor and is never sent automatically; recordings stop
  at 2 minutes. On box1 a real spoken sentence came back word for word in 1.7 s. Needs https or localhost, so open it
  through the SSH tunnel.
- **Pre-demo review fixes** (`test_review_fixes2.py`, 156 tests pass on box1):
  - A change request that adds fields no longer crashes the change.
  - Only a short "merge it" command merges the open PR. Other text that mentions merging is built as a change.
  - Agent tokens can't delete POCs, remove people or delete keys.
  - Uploads and generated HTML are served without script (`CSP: sandbox`, `nosniff`).
  - A failed first Bitbucket push is retried on the same repo, and the git token is never on a command line.
  - Deleting a POC stops its agents and its container.
  - A key or model change, or "try again", never deploys a broken build.
  - "Not applicable" no longer triggers the AI-model question.
  - On the frontend: sign-in retries, deleted or unshared POCs leave the screen, and send errors are shown.
- **Known, not fixed**:
  - POCs made before login have no owner. Any account can see them, and sharing one claims it.
  - Change branches stack: each PR includes earlier unmerged changes.
  - A removed member keeps receiving live updates until they reload the page.

## Late evening 24 Nov: PoC Studio, self-repair, DPA reuse

- **Name**: the product is now **PoC Studio** in the UI, chat, prompts, commit author and docs. Internal names
  (`pocmaker` package, `POCMAKER_*` settings, paths) are unchanged.
- **UI**:
  - A «/» handle at the middle of each side panel's edge collapses or expands it.
  - Channels can be renamed: click the title, or double-click (or ✎) in the list. Renamed channels keep their
    name when the brief is written.
  - Channels can be deleted: trash icon on hover, owner only.
  - The notification panel closes itself when nothing is left to answer.
- **Self-repair** (CuisineScope failed on a syntax error that two repair passes could not fix):
  - A Python write or edit that would stop a file compiling is refused, and the agent gets the error back.
  - Up to 12 repair passes (`repair_cycles`). A failure that doesn't change gets 30 steps and a note to try a
    different approach.
  - A working build is snapshotted before the design review. Design fixes that break it are rolled back.
- **DPA reuse**:
  - The survey records which DPA files to reuse (`survey.dpa_files`).
  - The build copies them into `vendor/dpa/<repo>/<path>`. The folder is read-only for agents, and the connector
    allowlist still applies.
  - The plan must include a task that adapts the files, and the README credits the repo.
- **Tests**:
  - 181 pass on box1 (`test_repair_loop.py`, `test_dpa_reuse.py` among them).
  - Live lab (`repair_lab.py` in the run kit, real model, copies only): 6/6 broken builds repaired to a working
    build. The cases were the CuisineScope failure replayed, and five breakages injected into the Invoice Tracker:
    a dangling `elif`, a renamed import, a renamed function, a frontend type error and a missing dependency.
  - All six were fixed in the normal integration step, in 1.6-3.1 minutes. Acceptance UI-flow tests still fail
    in places; they don't block a deploy.

## Review findings fixed

| Finding | Fix | Test |
|---|---|---|
| PoC Studio's own provider keys (from `.env`, loaded into `os.environ`) reached agent shell commands, build checks, the design-review server and process-mode installs | `sandbox.clean_env`: allowlisted variables only, credential-like names and models.yaml key names dropped; proxies and CA bundles kept | `test_review_fixes.py` (key isolation) |
| Docker deploy put user keys on the `docker run` command line (`ps`-readable) | temporary 0600 `--env-file` | `test_docker_env_file_is_private_and_removed` |
| A key saved while a redeploy was running was never applied | non-message steps queue behind the running step (`Orchestrator._queued`) | `test_step_requested_while_busy...`, `test_keys_saved_during_a_redeploy...` |
| Nested zips multiplied the zip-bomb limits | one upload-wide file/byte budget | `test_nested_zips_draw_from_one_upload_budget` |
| Files uploaded after the first build never reached the workspace, but coders were told to load them | staging runs every build; unstaged files are not advertised | `test_late_uploads...`, `test_files_over_the_size_limit...` |
| User change requests could be dropped after the user was told they'd be done | user tasks are never deduplicated away; a change to files of an unfinished task depends on it; the running task keeps file ownership | `test_user_change_*`, `test_running_task_keeps_ownership...` |
| A pricing.yaml mistake failed calls the provider had already served | pricing errors logged as `cost_usd: null` | `test_bad_pricing_does_not_raise` |
| `attachment_digests` could blow its budget with many files | names only past the budget | `test_attachment_digests_stay_within_budget` |
| A failed extraction's error text was saved as the document's content | no text file on error | `test_failed_extraction...` |
| Tests failed on native Windows | UTF-8 file IO, POSIX relative paths | full suite on Windows |

12 of the 14 regression tests fail on the `dev_lok` code; the other 2 guard behaviour that was already right.

## Gaps from `HANDOFF-dev_lok.md`

| # | Gap | Status |
|---|---|---|
| 1 | No feature testing | **Done (offline).** Tester agent writes API tests + UI click-through flows from the brief, acceptance criteria, contracts and user files; they run on a throwaway copy; the integrator fixes the app and can't edit tests (snapshot restored before each run); disputed tests go back to the tester. `acceptance.py`, `test_acceptance.py` (incl. a real pytest run catching a `total`/`grand_total` mismatch and a real Playwright run catching a 500 and a missing button). |
| 2 | Cross-agent contracts | **Done (offline).** Planner writes contracts (entities, API, module signatures, UI actions); a fallback call generates them if missing; `CONTRACTS.md` is read-only for coders and in every coder/integrator/tester prompt. |
| 3 | Key flow end to end | **Offline end to end**: API → orchestrator → deploy, two keys saved during a redeploy both reach the POC, PoC Studio's key never does. Still to do: one live run through the UI. |
| 4 | Agent shell commands unsandboxed | **Done on Linux/WSL with bubblewrap** (`sandbox.py`): read-only system, hidden home/repo/data/Windows profiles, writable workspace only, private package cache, own PID namespace. Windows/macOS: clean environment only. Inside its workspace an agent can still write files it doesn't own via the shell; the acceptance tests are protected by the snapshot. |
| 5 | Coding agents run without reasoning | **Not done.** Needs the agent loop on the Responses API; should be verified with a live key before switching. |
| 6 | DPA connector dummy, Sutradhar unconfigured, GitHub research unfinished | **Not done.** Needs the DPA API, Sutradhar credentials and a decision on GitHub research. |
| 7 | `.omas/` status pages stale | **Not done here.** Run an OMAS-Desk cycle. |

## Setup notes

- Linux/WSL: `sudo apt install bubblewrap` turns the filesystem sandbox on (`GET /api/health` → `sandbox.mode`).
  `POCMAKER_SANDBOX=bwrap` makes it mandatory.
- WSL needs a browser for the design review and the UI flows: `cd backend && uv run playwright install chromium`
  (plus `sudo uv run playwright install-deps chromium` if it reports missing libraries). Without one, both are
  skipped and reported as skipped.
- New switches: `POCMAKER_ACCEPTANCE_TESTS`, `POCMAKER_SANDBOX`, `POCMAKER_BWRAP_PATH` (README → Switches).

## Next, in order

1. A live run (OpenAI key in `.env`) of the invoice test pack end to end, with bubblewrap and Chromium installed in
   WSL: check that the tester's tests catch real bugs and the integrator fixes them; watch the added cost per build.
2. Gap 5 (Responses API for coder reasoning), measured against that baseline.
3. Gap 6 once the DPA API and Sutradhar access exist.
