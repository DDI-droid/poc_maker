# POC Maker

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

POC Maker never gives its own keys to the apps it builds. When a plan (or the code) needs a key, the user is asked
to submit that POC's own key now or later (notification + Deploy tab → Keys). Values are stored in
`data/secrets/<project>.json` (mode 600, git-ignored, outside the project folder), never in chat, answers or
prompts, and are injected only into that POC's container. Deployed POCs listen on 127.0.0.1 only.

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

## Layout

- `backend/pocmaker/`: FastAPI app (`api.py`), orchestrator, stages (`stages/`), model client (`llm.py`),
  multimodal ingestion (`ingest.py`), DPA connector interface + dummy (`connectors.py`)
- `frontend/`: React + Vite UI (chat, stage bar, notifications, brief / survey / plan / agents / deploy panels)
- `data/`: per-project state, uploads and generated POC workspaces (git-ignored)
