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

## Run (WSL)

```bash
scripts/dev.sh        # backend on http://127.0.0.1:8900, serves the built UI
scripts/dev.sh ui     # + Vite dev server with hot reload on http://127.0.0.1:5173
cd frontend && npm run build   # rebuild the UI served by the backend
cd backend && uv run pytest    # offline tests (model faked)
```

## Models

`backend/models.yaml` routes each role (orchestrator, planner, researcher, security, coder, vision) to any
OpenAI-compatible endpoint: local Ollama by default, the Sutradhar gateway once configured. Keys go in
`backend/.env` (`SUTRADHAR_API_KEY=...`), never in the yaml.

## Layout

- `backend/pocmaker/`: FastAPI app (`api.py`), orchestrator, stages (`stages/`), model client (`llm.py`),
  multimodal ingestion (`ingest.py`), DPA connector interface + dummy (`connectors.py`)
- `frontend/`: React + Vite UI (chat, stage bar, notifications, brief / survey / plan / agents / deploy panels)
- `data/`: per-project state, uploads and generated POC workspaces (git-ignored)
