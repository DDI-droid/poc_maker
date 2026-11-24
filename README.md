# PoC Studio

Turns an idea (text, sketches, screenshots, videos, PDFs, decks, spreadsheets) into a working, good-looking,
deployed proof-of-concept with minimal back-and-forth.

```
user input ─► Orchestrator ─► Clarify (chat) ─► Survey (parallel agents + DPA connector + security scan)
          ─► Plan (plan agent, graphical plan) ─► Develop (rounds of parallel coding agents)
          ─► Deploy (Docker on this machine) ─► Live (chat keeps iterating: change → rebuild → redeploy)
```

Agents can raise questions at any stage; they appear as UI notifications. Blocking questions pause the work that
depends on them, everything else carries on.

## Run (macOS or WSL)

Needs: uv, Node 20+, Docker (optional: without it the POC runs as a local process), an OpenAI-compatible model.
Recommended on Linux/WSL: `sudo apt install bubblewrap` (sandbox for agent commands, see below) and
`cd backend && uv run playwright install chromium` (design review and UI click-through tests need a browser).

```bash
scripts/dev.sh        # backend on http://127.0.0.1:8900, serves the built UI
scripts/dev.sh ui     # + Vite dev server with hot reload on http://127.0.0.1:5173
cd frontend && npm run build   # rebuild the UI served by the backend
cd backend && uv run pytest    # offline tests (model faked)
```

## Models

`backend/models.yaml` routes each role (orchestrator, planner, researcher, security, coder, vision) to any
OpenAI-compatible endpoint. Currently every role uses OpenAI `gpt-6-luna` (`reasoning_effort: high`, switched to
`none` automatically on tool calls, which `/v1/chat/completions` requires). Ollama and Sutradhar entries remain for
switching back. Keys go in `.env` at the repo root or in `backend/.env` (`OPENAI_API_KEY=...`), never in the yaml.

## Keys for the generated POCs

PoC Studio never gives its own keys to the apps it builds. When a plan (or the code) needs a key, the user is asked
to submit that POC's own key now or later (notification + Deploy tab → Keys). Values are stored in
`data/secrets/<project>.json` (mode 600, git-ignored, outside the project folder), never in chat, answers or
prompts, and are injected only into that POC's container. Deployed POCs listen on 127.0.0.1 only.

When the POC has AI features, the chat asks which model it should use: **DPA Sutradhar** (on-prem, no key needed;
`POCMAKER_SUTRADHAR_BASE_URL`, `POCMAKER_SUTRADHAR_MODEL`, `POCMAKER_SUTRADHAR_KEY_REQUIRED`), **OpenAI**, or another
OpenAI-compatible endpoint (base URL asked). Then the model (from the endpoint's own list when it answers), then the
key in a masked field in the chat. The POC gets `LLM_BASE_URL`, `LLM_MODEL` and its key; an answer given after the POC
is live restarts it with the new settings (`pocllm.py`).

## DPA connector

With `POCMAKER_BITBUCKET_WORKSPACE` set, the survey's internal assets come from DPA's Bitbucket: only the repos in
`POCMAKER_BITBUCKET_REPOS` (default `healthcare_poc,social_listening`), any branch, read-only. Credentials in `.env`:
`BITBUCKET_EMAIL` + `BITBUCKET_API_TOKEN` (Atlassian API token, scope `read:repository`) or `BITBUCKET_ACCESS_TOKEN`.
Without a workspace the dummy catalog is used; with a workspace but no credentials there is no DPA connector at all.

**Publishing (`POCMAKER_BITBUCKET_PUSH=true`).** The first time a POC goes live, PoC Studio creates a new private repo
`poc-<name>-<id>` and pushes `main` (optional: `POCMAKER_BITBUCKET_PROJECT` for a shared project). Each later change is
pushed to its own branch `change/<n>-<title>` with a pull request; the chat asks whether to merge it (or say "merge it").
The token then also needs `write:repository`, `admin:repository`, `read:pullrequest`, `write:pullrequest`; without an email it is sent as Bearer. The git
history lives in the project folder, outside the agents' workspace; dependencies, builds, databases, logs and the
user's uploads (`data/uploads`) are never committed, and the token is never stored in git (`gitpush.py`).

## Login and shared POCs

`POCMAKER_AUTH_REQUIRED=true` turns on sign-in (users in `data/auth.db`, scrypt passwords, HttpOnly session cookie;
`POCMAKER_ALLOW_SIGNUP` to close sign-up). A POC is visible to its owner and the colleagues it is shared with (People
panel, by email); everyone sees the same chat, and every change request is planned into parallel tasks. **Add my
agent** issues a personal token: the person's own agent (e.g. a Claude Code session) can read the POC and post into its
chat as "<name>'s agent". Off by default (single user, as before).

## Documentation

Once a POC is live, the chat offers documentation: a user guide written from screenshots of the running app's pages,
a technical "how it works", or both. Saved as `docs/USER_GUIDE.md` / `docs/HOW_IT_WORKS.md` in the POC (plus HTML
versions linked from the chat).

## Voice input

The mic next to ＋ in the chat composer dictates a message: click to record, click again to stop (it stops by itself
after 2 minutes). The recording goes to `POST /api/transcribe` (max 25 MB, people only, not agents), which sends it to
the `transcribe` role in `backend/models.yaml` (OpenAI `gpt-4o-transcribe`, `/v1/audio/transcriptions`); the text lands
in the message box at the cursor to edit and send, never sent by itself. The language is auto-detected, so mixed
Hindi/English works (`POCMAKER_TRANSCRIBE_LANGUAGE=en` or `hi` forces one). Browsers give the microphone only to https
or localhost pages (the ssh tunnel counts). Without a `transcribe` role (e.g. an on-prem models file), `GET /api/health`
shows `"transcription": false` and the mic says voice input is not set up. Recordings are not stored; transcriptions
are logged, not in the cost audit (audio tokens aren't priced there).

## How a build is checked

- **Contracts.** The plan fixes entities (exact field names), API routes and shapes, cross-module signatures and
  which route each UI action calls. They are written to `CONTRACTS.md` in the POC workspace, read-only for coders,
  and every coding agent works from them, so parallel agents don't guess each other's names.
- **Build checks.** Dependencies install, Python compiles and imports, the app boots and answers, the frontend
  builds, every CSS class is styled.
- **Acceptance tests.** A tester agent writes `tests/acceptance/test_api.py` and `ui_flows.json` from the brief, the
  acceptance criteria, the contracts and the user's files (not from the code). They run on a throwaway copy of the
  workspace; UI flows are executed by PoC Studio's own Playwright and fail on any 5xx. The integrator fixes the app
  until they pass; it can't edit the tests (it can dispute one, and the tester re-checks it against the brief).
- **Design review.** Screenshots scored by the vision model; a UI agent fixes what it reports.

## Sandbox

Agent shell commands, build checks, acceptance runs and process-mode POCs never see PoC Studio's environment (its
provider keys). On Linux/WSL with bubblewrap they also run in a filesystem sandbox: the system is read-only; home,
this repo, `data/` (other projects, stored keys) and WSL's Windows user profiles are hidden; only the POC's workspace
and a private package cache (`data/sandbox-cache`) are writable. `GET /api/health` shows the mode.

## Cost audit (internal, not in the UI)

Every model call, including failed ones, is logged to `data/audit/llm_calls.jsonl` with project/stage/agent/step
attribution and token split. Verified prices live in `backend/pricing.yaml`.

```bash
cd backend && uv run python scripts/cost_report.py [--project <id>] [--calls] [--csv out.csv]
```

## Switches (env, prefix `POCMAKER_`)

- `GITHUB_ENABLED=true`: GitHub search/repo tools in the survey (off by default; unfinished, unauthenticated search
  is rate-limited).
- `UI_REVIEW_ROUNDS=2`: screenshot design review rounds after the build (0 turns it off).
- `ACCEPTANCE_TESTS=true`: tester agent + acceptance tests in the build (false turns them off).
- `SANDBOX=auto`: `auto` (bubblewrap when usable, else clean environment only), `bwrap` (refuse to run
  agent commands without it) or `off`. `BWRAP_PATH` points at a bwrap binary that isn't on PATH.

## Layout

- `backend/pocmaker/`: FastAPI app (`api.py`), orchestrator, stages (`stages/`), model client (`llm.py`),
  multimodal ingestion (`ingest.py`), DPA connector interface + dummy (`connectors.py`), contracts and acceptance
  tests (`acceptance.py`), process isolation (`sandbox.py`)
- `frontend/`: React + Vite UI (chat, stage bar, notifications, brief / survey / plan / agents / deploy panels)
- `data/`: per-project state, uploads and generated POC workspaces (git-ignored)
