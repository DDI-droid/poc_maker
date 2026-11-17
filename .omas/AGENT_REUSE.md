# Deciding whether to reuse an agent

You decide, case by case, whether to resume an existing agent or start a new one. There is no fixed list of roles that must be persistent. Use this principle and the questions below.

## The principle
**Reuse an agent when its standing context still fits the new task and only the input changes.** The standing context is its role, instructions, rubric or protocol, and what it has learned. Reuse saves cost and carries useful memory forward.

**Start a new agent when that context no longer fits, or would get in the way.**

## Questions to ask before each new task
1. **Same job, new input?** Would I give it essentially the same instructions, with only the file, round or item changed? If so, reuse is the natural choice.
2. **Does its memory help?** Does it know earlier results, mistakes, file layouts or decisions that make this task better? If so, reuse.
3. **Would its memory hurt?** Has it seen something it must not use here: its own earlier work it is now meant to judge, hidden or held-out results, or a different project's assumptions? If so, start fresh.
4. **Has the job changed?** If the role, instructions or criteria are different, it's a different agent. Start fresh.
5. **Is its context large, stale or drifting?** Hand off: write a compact summary (what it knows, open questions, file pointers), start a successor (`<role>-2`), and note the handoff so the lineage stays visible.

## Examples (illustrations, not rules)
- An agent reviewing several different reports against the same style guide can usually be reused; only the report changes. It should not review a report it helped write.
- An agent scoring each new round with the same method can be reused; its memory of earlier rounds is useful.
- A one-off build or migration is usually a one-shot: it finishes and isn't needed again.

## How the hub classifies agents
OMAS marks an agent **persistent** when it has been resumed at least once, or when its **description** names a standing role (reviewer, critic, rater, scorer, experimenter, hypothesis agent, watcher) or an explicit reuse phrase ("each round", "every report", "reuse", "recurring", …). Phrases inside the task prompt don't count, so name reusable agents accordingly. A `persist:` prefix in the description is an optional explicit override. Everything else is **one-shot**; finished one-shots are hidden at "Live" (tick "finished one-shot agents" to show them) and reappear when you scrub the time slider back. Projects can tune these description patterns with `persistent_patterns` in `.omas/config.json`.

Keep at most 3 subagents active at a time per lead.
