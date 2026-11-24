# PoC Studio: handoff (start here)

PoC Studio turns an idea (text, sketches, PDFs, decks, spreadsheets, zips) into a working, deployed proof-of-concept:
Clarify (chat) → Survey (parallel research agents, DPA's Bitbucket, security vetting) → Plan (tasks, binding contracts,
acceptance criteria) → Develop (parallel coding agents, acceptance tests, integrator, self-repair, design review) →
Deploy (Docker) → Live (change requests, docs, Bitbucket). Agent freeze for DAPL: end of day 24 Nov 2026.

Older detail: `HANDOFF-dev_lok-fixes.md` (review fixes, live results log), `HANDOFF-dev_lok.md` (original build).

## Day 0: get access (if you are starting from nothing)

Do these in order. No passwords or private keys belong in this file or in git: ask Anshul for anything secret.

1. **Be on DPA's network.** box1 and the on-prem model are reachable only inside DPA's LAN (office network or VPN).
2. **GitHub.** Ask Anshul to add your GitHub account to `DDI-droid/poc_maker` (private repo).
3. **Your own SSH key for box1** (never copy someone else's key):
   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/pocmaker_box1 -C "<your name> poc-maker"
   ```
   Send the **public** file (`~/.ssh/pocmaker_box1.pub`) to Anshul. He adds it on box1 with
   `ssh box1 "cat >> ~/.ssh/authorized_keys" < pocmaker_box1.pub`.
4. **SSH config entry.** Add to `~/.ssh/config` (Linux/macOS/WSL), or `C:\Users\<you>\.ssh\config` (Windows OpenSSH):
   ```
   Host box1
     HostName 10.204.240.182
     User dpa-ai
     IdentityFile ~/.ssh/pocmaker_box1
     StrictHostKeyChecking accept-new
     ServerAliveInterval 30
   ```
   (Anshul's own entry is the same with `IdentityFile ~/.ssh/dpa_sutradhar`, in WSL's `~/.ssh/config`.)
5. **Test:** `ssh box1 hostname` should print `itmumgpu0024`. If it times out: box1's address comes from DHCP and its
   wifi drops sometimes (twice on 24 Nov). Ask someone at the machine to run `hostname -I` and update `HostName`.
6. **Open the UI** through a tunnel: `ssh -N -L 8900:127.0.0.1:8900 -L 9101:127.0.0.1:9101 box1`, then open
   http://localhost:8900 (add `-L 91xx:127.0.0.1:91xx` for each deployed POC you want to open).

**About box1.** Ubuntu 22.04, 12 cores, 31 GB RAM, Docker, bubblewrap, uv, Node 24 (in `~/.local`), `gh` (logged in as
DDI-droid, so `git pull`/`push` work in the clone). It is a **shared account** (`dpa-ai`): other work runs there too
(the CyberGym benchmark: `cge-*` containers, `~/cybergym*`, `~/Documents/Anshul/cybergym-*`). Touch only PoC Studio's
things: containers named `pocmaker-*`, `~/Documents/Anshul/poc_maker`, `~/pocmaker-run`. Non-interactive SSH misses
some PATH entries: start commands with `export PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH`. Commits made
in the box1 clone use a repo-local identity (DDI-droid's no-reply address); set your own there if you commit as yourself.
The on-prem model (`http://10.204.240.167:8888/v1`, mimo, no auth) is reachable only from box1.

**Local development (optional, your laptop).**
```bash
git clone https://github.com/DDI-droid/poc_maker && cd poc_maker && git checkout dev_lok-fixes
cd backend && uv sync && uv run pytest          # Python 3.11+ (uv installs it)
cd ../frontend && npm ci && npm run build      # Node 20+
```
A local run needs an OpenAI key in `.env` at the repo root (ask Anshul; never commit it). On Windows the sandbox,
Playwright and symlink tests are skipped.

**Who to ask.** Anshul Thakur (owner: box1 access, keys, Bitbucket), Lokesh Khandelwal (original `dev_lok` work),
Shashank Ghosh.

## Where things are

| What | Where |
|---|---|
| Code | GitHub `DDI-droid/poc_maker` (private), branch **`dev_lok-fixes`** (PR #1 into `main`) |
| Running instance | **box1** (`dpa-ai@10.204.240.182`, DPA LAN; the IP can change): clone at `~/Documents/Anshul/poc_maker` |
| Secrets | `~/Documents/Anshul/poc_maker/.env` on box1 (git-ignored, mode 600): `OPENAI_API_KEY`, `BITBUCKET_API_TOKEN`, `POCMAKER_*` switches. Never commit or print them |
| Run kit (test scripts) | `~/pocmaker-run/` on box1 (see "Testing") |
| Data | `~/Documents/Anshul/poc_maker/data/` (projects, audit log of every model call, `auth.db`) |

## Run it

On box1:
```bash
setsid -f bash ~/pocmaker-run/serve.sh >> ~/pocmaker-run/server.log 2>&1 < /dev/null   # start (port 8900)
kill $(ss -ltnp 'sport = :8900' | grep -o 'pid=[0-9]*' | cut -d= -f2)                    # stop
curl -s http://127.0.0.1:8900/api/health      # models, sandbox mode, DPA connector, Bitbucket publishing
```
From a laptop: `ssh -L 8900:127.0.0.1:8900 -L 9101:127.0.0.1:9101 box1`, then open http://localhost:8900 (deployed POCs
listen on 127.0.0.1:91xx; forward the port you need). After `git pull`: `cd backend && uv sync`,
`cd frontend && npm run build`, restart.

Tests: `cd backend && uv run pytest` (113 pass on box1; on Windows 3 skip: bubblewrap, Playwright, symlinks).

## Configuration (env, prefix `POCMAKER_`, in `.env`)

- Models: `backend/models.yaml`, every role on OpenAI **`gpt-6-luna`** (`gpt-6.1-luna` does not exist for our key). Tool
  calls run with reasoning off (OpenAI rejects tools + reasoning on this model). On-prem alternative (Sutradhar/mimo):
  `POCMAKER_MODELS_FILE=~/pocmaker-run/models.box1.yaml` (mimo can't read images: set `UI_REVIEW_ROUNDS=0`).
- `SANDBOX=bwrap` (agent commands in bubblewrap), `MAX_PARALLEL_AGENTS=4`, `REPAIR_CYCLES=2`, `ACCEPTANCE_TESTS=true`,
  `UI_REVIEW_ROUNDS=2`.
- Login: `AUTH_REQUIRED=true` (off by default), `ALLOW_SIGNUP`.
- DPA connector: `BITBUCKET_WORKSPACE=decimal-point-analytics`, `BITBUCKET_REPOS=healthcare_portal,social_listening`.
- Publishing: `BITBUCKET_PUSH=true` (on). Optional `BITBUCKET_PROJECT`; per-POC projects need workspace admin.
- POCs' own AI: `SUTRADHAR_BASE_URL` (default `http://10.204.240.167:8888/v1`; the `.90:8011` gateway was down),
  `SUTRADHAR_MODEL=mimo-v2.6-flash`.

## What it does now (all on `dev_lok-fixes`)

- **Build reliability**: coding agents get a write deadline, a step budget per owned file, loop guards (repeated calls,
  8 calls/step, bounded context); failed tasks get a recovery agent; up to 2 self-repair passes; a build that still
  fails is **not** deployed; `requirements.txt` is generated from imports if missing; Docker images never carry
  databases, test data or dependencies.
- **Change requests** (from anyone on the POC or their agent) are planned into parallel tasks every time; new routes
  and fields join the binding contracts; the chat shows a "Change plan".
- **POC's own AI**: when a POC uses a model, the chat asks provider (DPA Sutradhar / OpenAI / other) → model → key
  (masked field; keys never in chat). POCs never get PoC Studio's keys.
- **Login + shared POCs**: owner + members, People panel, **Add my agent** tokens (a person's own agent can read the
  thread and post as "<name>'s agent"), authors shown in chat.
- **Documentation**: after the first deploy the chat offers a user guide (from screenshots of the running app) and/or
  a technical how-it-works (`docs/` in the POC, HTML linked from chat).
- **DPA connector**: survey agents read `healthcare_portal` and `social_listening` (any branch; others refused).
- **Bitbucket publishing**: each POC gets its own repo (`poc-<name>-<id>`, `main`); each change → branch
  `change/<n>-<title>` + pull request; "merge it" in chat (or the question) merges it.

## Testing

Automated full build on box1 (the invoice-tracker pack; a driver answers like a user, always the first option):
```bash
bash ~/pocmaker-run/run_test.sh            # fresh server + build; logs: ~/pocmaker-run/drive.log, server.log
tail -f ~/pocmaker-run/drive.log           # stages; "LIVE {...url...}" or "BUILD FAILED" at the end
~/Documents/Anshul/poc_maker/backend/.venv/bin/python ~/pocmaker-run/inspect_poc.py http://127.0.0.1:91xx \
    ~/pocmaker-run/shots ~/pocmaker-run/samples    # screenshots + real upload of the 6 sample invoices
```
The pack (`Invoice_Tracker_Test_Pack.zip`, from `make_pack.py`) contains `expected_results.md`: the flags each sample
invoice must get (INV-1001 OVERDUE; resent copy DUPLICATE+OVERDUE; 1002 none; 1003 TAX_TYPE_MISMATCH+OVERDUE; 1004
TOTAL_MISMATCH; 1005 GSTIN_INVALID+UNKNOWN_VENDOR). Login/collaboration browser test: `bash ~/pocmaker-run/collab_up.sh`
(second instance on 8901, two users + an agent).

Manual checklist (UI at http://localhost:8900):
1. New POC → describe it, attach a pack → answer Clarify → watch Survey/Plan/Build; the app opens from "Open live POC".
2. If it has an AI feature: the provider/model questions appear in the chat; Sutradhar needs no key.
3. Live: ask for a change ("add a vendor filter") → Change plan message → parallel tasks → redeploy → Bitbucket branch
   + PR link → reply "merge it".
4. Answer the documentation offer → open both links (guide shows screenshots).
5. With `AUTH_REQUIRED=true`: two accounts, share a POC by email, Add my agent (curl the token), a third account gets 404.
6. Survey of a healthcare or social-listening idea should list the DPA repo with its branch.

## Latest results (24 Nov, box1)

Build 3 (invoice pack + AI "explain flags", OpenAI): live in **17 min, 201 model calls, $0.11**; 10/10 tasks, all build
checks, API acceptance 11/11, UI flows 5/6, flags correct, design review 6/10, docs generated in 46 s. Bitbucket:
reading both repos and publishing (repo → main → change branch → PR → merge) verified on the real workspace (test repo
`poc-poc-maker-connection-check-7c899a`). Login/collaboration verified in a browser on box1.

## Known gaps

- The integrator doesn't always fix failing acceptance tests (build 3: the reject-with-comment UI flow; build 1 on mimo:
  GSTIN rule and an API shape mismatch). Acceptance failures don't block deploy; build-check failures do.
- Design review plateaus around 6/10.
- A message sent while a Clarify turn is running misses the brief (it is applied at the first Develop checkpoint).
- Login is on only for the browser test so far; not yet used through a full build.
- POC repos land in Bitbucket's default project "DPA" (creating projects needs workspace admin).
- box1's network has dropped twice; keep a recorded demo as backup.

## Security notes

- The OpenAI and Bitbucket tokens were pasted in a chat: **rotate both after the demo** and update box1's `.env`.
- Agent commands run in bubblewrap (read-only system, hidden home/repo/data, writable workspace only); PoC Studio's own
  keys never reach agents or POCs; Bitbucket tokens go only in a per-push HTTP header.
