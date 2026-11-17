# Report review protocol (required before anything goes on OMAS)

Every report an agent writes — a one-off result, a round of the loop, or an update to a living report — goes through these steps before it is published on the OMAS hub (http://localhost:8800).

**If a report desk is registered** (`omas shared list`, or `.omas/shared-agents.json` lists `Report-Desk`), do not
spawn your own critics: send the **manager** `REPORT DESK: review <report path>; sources: <files>`. The manager forwards it
to the desk (its persistent subagent), which runs steps 2–4 below with its critics, sends back numbered fixes through the
manager, re-checks and publishes. Spawn your own fresh critics only when no desk is registered.

## 1. Write
Follow `.omas/REPORT_STYLE.md` (start from `.omas/report_template.html`): "What we found" first, the story (question → what we did → what we saw → what it means → next), visuals over text, one page scroll, every number traceable to a source file, every link working.

## 2. Critic (accuracy) — a fresh subagent
Spawn a subagent that has NOT seen your reasoning. Give it the report path and the source data / result files. Ask it to check:
- Every number and claim against the source files (quote file + value for anything that doesn't match).
- Claims that go beyond the evidence (e.g. "verified", "predicts", "causes" without the test that supports it); missing caveats, denominators or uncertainty.
- Measured outcomes vs. proxies vs. model predictions kept distinct; exploratory vs. held-out kept distinct.
It returns a numbered list of issues (or "no issues"). Fix every issue, or write down why not.

## 3. Design critic (readability) — a second fresh subagent
Give it the fixed report and `.omas/REPORT_STYLE.md`. Ask it to check:
- Would a busy executive get the point from the first screen? Is it a story, not a log?
- Too much text? Where would a chart, number tile or small table say it better?
- One page scroll (no iframes, no inner scroll boxes), readable on a phone, dark theme intact.
- Every link works: run `python3 -m omas check-links <file>` .
It returns a numbered list of fixes. Apply them.

## 4. Publish on OMAS
- Register it in `.omas/reports.json` (id, date, thread, kind, title, path, one-line takeaway, status `final` or `living`).
- Pin it on the board (`.omas/board.json`) if it matters to the user right now.
- Add one line to the relevant changelog (`changelogs listed in `.omas/config.json`).
- Save both reviews next to it as `<report>.review.md` (critic issues → what you changed; design issues → what you changed).
- Tell the manager (or the user) the path, the one-line takeaway, and that both reviews passed.

Living reports repeat steps 2–4 for each update. Small fixes (typos, a broken link) can skip the critic but not the link check.
