# Report style guide

Every report a human reads in this project follows this guide. Start from
`.omas/report_template.html`; it implements everything below. The hub runs at
`http://localhost:8802` (change `port` in `.omas/config.json` and these links change with it).

## 1. Structure: tell it as a story

Write sections in this order:

1. **Title.** Plain words. Say the subject, not the internal codename.
2. **Dek.** One italic sentence that gives the answer, not the topic.
   Good: "The cache halves median latency on real traffic." Bad: "Cache analysis."
3. **What we found.** 3–5 bullets in plain language. This is the whole report for someone
   who reads nothing else. Put the headline number in the first bullet. Include the most
   important null result or limitation.
4. **Key numbers.** 2–4 stat tiles.
5. **The question.** What we wanted to learn, and why it matters.
6. **What we did.** The method in a few sentences, plus a flow strip (n in → n kept → n analysed).
7. **What we saw.** The results, with at least one visual.
8. **What it means.** What the result lets us do (green note) and what it does not (amber note).
9. **What's next.** Concrete next actions.
10. **Limits.** Short bullets: sample size, observational vs randomized, estimate vs measurement, data already looked at.
11. **Sources.** Links to the original output and to the data files that every number came from.

A report about a plan, design or changelog uses the same frame. "What we saw" becomes
"What's done / what's blocked", and "What we found" becomes "In short".

## 2. Voice

- Short paragraphs: four sentences at most. One idea per paragraph.
- Plain words. Prefer the everyday phrase unless the exact metric matters.
- The first time you use a term of art, explain it in one line, or wrap it in
  `<span class="term" title="definition">`.
- Be exact about evidence. Keep **measured** results apart from **estimates**, **model predictions**
  and **proxies**. Say whether something was *executed*, *verified* or only *proposed*.
- Report null and failed results with the same prominence as positive ones.
- Avoid walls of text. If a section runs past about 150 words, add a visual or split it.

## 3. Visuals

- Every report needs at least one visual that carries the main finding. Pick from:
  stat tiles, an HTML bar chart (`.bars`, with `--v` as % of the track), a diverging bar (`.bars.div`),
  a flow strip (`.flow`), good/warn/bad notes, or a small table.
- Give each chart a title that states the takeaway ("Retries fix most timeouts"), not just "Timeouts".
- Every chart has a caption that names its source file, the sample size, and what the bar length means.
- Tables: 8 rows at most, numbers right-aligned in mono font. Link to the full table instead of pasting it.
- Colors: series use `--s1..--s4` in that fixed order; context or baseline bars use `--base`.
  Green, amber and red (`--good/--warn/--bad`) are reserved for status and always come with a word
  (pill or label), never color alone.
- One axis per chart. Never draw two different scales on one chart.
- Use Chart.js only when HTML bars can't do the job (for example, a time series). Pin the version from
  cdnjs, e.g. `https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js`.
- Before you hand off, take a screenshot and look at it, e.g. with headless Chrome:
  `"<chrome>" --headless=new --window-size=1400,1000 --virtual-time-budget=6000 --screenshot=<png> <url>`.

## 4. Numbers come from sources

- Every number must appear in the original output or in a named source file. Do not round in ways
  that change meaning. Do not invent, extrapolate or "fill in" numbers to make a chart.
- If the data for a chart doesn't exist, use a simpler visual (callout, stat tile, two-bar comparison)
  built from numbers you do have.
- Say what each rate or correlation is computed over (n, unit) and over which split.
- Model scores and agreement rates are not calibrated probabilities. Don't present them that way.

## 5. Links

- Local files go through the hub:
  - HTML and PDF reports open directly as full pages at `http://localhost:8802/files/<project-relative path>`
    (files in an extra root: `http://localhost:8802/root/<root name>/<path>`).
  - Markdown, txt and json open in the typeset reader: `http://localhost:8802/read?path=<path>`
    (or `?path=<root name>:<path>`). Never send HTML or PDF through the reader.
  - The hub serves report-type files only (`.html .md .json .jsonl .txt .csv .pdf` and images/fonts/media),
    and never hidden folders (`.git`, `.env`, …), dependency folders or anything named like a credential.
- Never use relative links (`../foo.html`) or `file://` paths. Browsers block `file://` from http pages,
  and relative paths break once a file is served from somewhere else.
- All non-anchor links (originals, data, other reports) open in a new tab: `target="_blank" rel="noopener"`.
  The template's script enforces this. The `← hub` link is the one exception: it opens in the same tab.
- `/read?path=…` always returns 200, even when the file is missing. Verify links with the checker,
  which probes the underlying file: `omas check-links reports/<id>.html` must print `broken: 0`.
- Never link to credentials, tokens or private internals.

## 6. Files and catalog

- Reports live at `reports/<report-id>.html` in the project (any project path works). Each one is
  self-contained: inline CSS and JS, with Google Fonts and pinned cdnjs only.
- Never edit an original experiment output. Write the narrative report next to it.
- Register the report in `.omas/reports.json`:
  `{"id", "date": "YYYY-MM-DD", "thread", "kind", "title", "path", "takeaway", "status": "final|living|draft", "original"?}`.
  `takeaway` is the dek sentence.
- The masthead (eyebrow, title, dek) is always visible, and a small `← hub` link
  (`http://localhost:8802/#reports`) sits at the top.

## 7. One page, one scroll

- **No embedded frames.** Never put a report, explorer or PDF inside an `<iframe>`, `<object>` or `<embed>`.
  Link to it instead. Links to originals open in a new tab.
- **No nested scroll containers.** Don't use `max-height` or fixed `height` together with `overflow:auto/scroll`,
  or scrollable code/log boxes that trap the mouse wheel. The page has exactly one vertical scroll: the browser's.
- Only wide tables may scroll, and only horizontally (the template does this below 700px).
  If a table needs vertical scrolling, it's too long: trim it to 8 rows and link the full table.
- Images can be cropped (`object-fit`), but never put in a scroll box. Link to the full-size image.
- No `position:fixed` or sticky panels that take up reading space.

## 7b. House rules for findings (founder)

- **Findings are visual.** Every quantitative finding is a small table *and* a plot. Prose is one takeaway
  line per finding; no long bullet lists of numbers.
- **Terse.** Short table cells, no padding. Detail that lives in the repo gets a link, not a paragraph.
- **Plain English** a 12-year-old can follow. Define each term of art once.
- **Plots from aggregates only** (counts, rates, means with n), never raw private rows.
- **Plot rules:** pick the chart for the job (magnitude: bars; change over time: line; a single headline
  number: a stat tile, not a chart). One axis per chart. Thin marks, recessive grid, a takeaway title,
  a caption with source and n. Colour follows the entity (never its rank) and categorical hues keep a fixed
  order; use a colour-blind-safe palette and never colour alone: a legend for 2+ series, direct labels for
  up to 4. Text stays in text colours, not series colours. Green/amber/red are only for status and always
  come with a word or icon. Check light and dark.

## 8. Checklist before handing off

- [ ] "What we found" box comes first, with 3–5 plain bullets
- [ ] At least one visual carries the main finding, with a takeaway title and a sourced caption
- [ ] Every quantitative finding has a table and a plot (aggregates only); prose is one line per finding
- [ ] No paragraph longer than 4 sentences, and every term of art is defined once
- [ ] Every number traces to the original or a named source file
- [ ] Limits section is present and mentions sample size and evidence type
- [ ] `omas check-links <file>` prints `broken: 0`
- [ ] Screenshot checked: no overflow, no overlapping labels, readable at 1400px and at phone width
- [ ] One page scroll only: no iframes, no inner scroll boxes; masthead and hub link visible
- [ ] `.omas/reports.json` updated and still valid JSON

## Template snippet

```html
<section class="found"><div class="h">What we found</div><ul>
  <li><strong>Headline:</strong> retries recover 91% of timed-out jobs (n = 412).</li>
  <li>Cold starts still cause most remaining failures.</li>
  <li>One week of traffic; not a controlled experiment.</li></ul></section>

<figure><div class="ft">Retries fix most timeouts</div>
  <div class="bars">
    <div class="bar"><span class="k">With retries</span><span class="t"><i style="--v:91"></i></span><span class="v">91%</span></div>
    <div class="bar"><span class="k">Without</span><span class="t"><i style="--v:54;--c:var(--s2)"></i></span><span class="v">54%</span></div>
  </div>
  <figcaption>Source: runs/summary.json. n = 412 jobs. Bar length = share of jobs that completed.</figcaption></figure>
```
