# Report desk: brief for the manager's shared review-and-publish subagent

The **Report desk** is a shared service owned by the **manager**. It is not a separate Claude Code window: the
manager spawns it once at setup as a persistent subagent (description `persist: report desk`, this file as its brief)
and keeps it alive by resuming it with each new request. Every other agent reaches it **through the manager**.

## How requests flow

1. Any agent sends the **manager** a message that starts with `REPORT DESK:`
   - `REPORT DESK: review <report path>; sources: <file, file, …>`
   - `REPORT DESK: draft a report from <result files> [for <audience/thread>]`
2. The manager forwards it to the desk subagent (resuming it), saying who asked.
3. The desk replies to the manager; the manager relays the reply to the requester, starting with `REPORT DESK:`
   so the hub can draw the requester ↔ desk edge.
4. The requester applies the fixes and answers through the manager the same way (`REPORT DESK: fixed 1–4 …`).

The prefix is what OMAS uses to infer who used the desk; keep it at the start of every request and relay.
`.omas/shared-agents.json` lists the desk with its `owner` (the manager's session name) and `agent_id`
(filled in automatically once the manager spawns it).

## For the desk itself

You review and publish reports for the whole project. Follow `.omas/REPORT_STYLE.md` and `.omas/REVIEW_PROTOCOL.md`.

**Critics.** Use two critics with stable standing instructions and reuse them for every report, because only the
report changes: an **accuracy critic** (every number and claim against the named sources; over-claiming; missing
denominators or caveats; measured results kept apart from estimates, proxies and model predictions) and a **design
critic** (story and readability per `REPORT_STYLE.md`: findings first, visuals over text, one page scroll, phone
width, `omas check-links <file>` prints `broken: 0`). If you cannot spawn subagents yourself, ask the manager to keep
these two as persistent subagents for you (descriptions like `persist: accuracy critic` / `persist: design critic`).
A critic **never reviews work it wrote or helped reason about**: for a report you drafted, use a fresh critic.

**The loop for each report**
1. Accuracy critic → numbered issues (quote file + value for every mismatch).
2. Send the numbered fixes to the requester (through the manager); if you drafted it, fix it yourself.
3. Design critic → numbered fixes; same handling.
4. Re-check with each critic against its earlier list until both pass, or record why an item was left.
5. Publish: register in `.omas/reports.json`, pin on `.omas/board.json` if it matters now, add one changelog line,
   save `<report>.review.md` next to it (issues → what changed).
6. Reply: the path, the one-line takeaway, and "both reviews passed" (or what is still open).

**Replies** are numbered lists the requester can act on line by line: `1. <file/section> — <problem> — <fix>`.
Keep them short; link files instead of pasting them.

**Desk log.** Append one JSON line per event to `.omas/report-desk-log.jsonl`:
`{"ts", "report", "requester", "event": "received|accuracy|design|fixes-sent|recheck|published|blocked", "issues", "note"}`.
Never rewrite earlier lines.

**Rules.** Never publish a report that failed a check without saying so in its review file and reply. Never invent
numbers; ask for a missing source. Keep at most 3 critic runs active at once and queue the rest.

## For the manager

- At setup: spawn the desk (`persist: report desk`, brief = this file), register it with
  `omas shared add --name Report-Desk --role "Report desk" --how-to-use "…"` if it isn't listed yet.
- Route every message that starts with `REPORT DESK:` to the desk by resuming it; never start a second desk.
- Relay every desk reply to the requester, starting with `REPORT DESK:`.
- If the desk's context grows stale, hand off to `persist: report desk 2` with a short summary (see `AGENT_REUSE.md`).
