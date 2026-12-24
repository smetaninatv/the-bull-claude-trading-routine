# No-broker runs: cloud research, results by email

`/premarket-research` and `/market-open` can run with **no IB Gateway**: in a
cloud scheduled task while the laptop is off, or locally when Gateway is down.
They do the full analysis and send the results; **you place any order
yourself** in the IBKR app, or later in a local session.

`lib.ibkr.broker_available()` decides: False → no-broker mode.

## What changes in no-broker mode

| Step | With IB Gateway | No-broker |
|---|---|---|
| Connect, `set_delayed` | yes | skip |
| Daily bars | `lib.data.historical_bars` | `lib.screener.yahoo_bars` |
| Holdings, resting orders, holdings review | from IBKR | skip; say "holdings not checked (no broker)". Fold in `config/watchlist.txt` pins only |
| Available funds / buying power | `account_value(...)` | not known; say so |
| Sizing | `lib.config.position_size` off the IBKR net liquidation value | same function; it falls back to `account.size_usd` |
| Building / transmitting orders | `prepare_entry` → approval → `transmit` | never; each order becomes an **action item** |
| Session schedule | IBKR hours cache | `lib.hours` falls back to standard hours: an early close is not known |

Everything else — scan boards, dip-reversion board, catalysts (web search),
sentiment, levels, charts, reasoning — runs as usual.

## Scheduled cloud runs

A cloud schedule is in UTC, so each routine is scheduled **twice** (one per
US daylight-saving state). First thing in a scheduled run:

```python
from lib.desk import cloud_window
ok, why = cloud_window("premarket-research")   # or "market-open"
```

If `ok` is False, stop at once and send nothing (that's the other schedule's
turn, or there's no session today). Windows: `cloud.windows` in
`config/strategy.yaml`.

Setup in a fresh cloud checkout:

```bash
python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt
```

## The email: decision only

The email is read on a phone to decide what to place. It holds only what
changes that decision; everything else stays in the report file. **Say each
fact once.** If it's in the table, don't repeat it in prose.

Sections, in this order:

1. **Headline**: 1–2 lines, e.g. `0 buy now · 5 limit buys to rest · tape
   6/10 moderate. Place at most 2–3 (holdings not checked).` If nothing is
   worth placing, say so here and stop after Skipped.
2. **Action items**: a table with only the orders to place, best first:
   `# | Sym | Do | Now | Shares | Limit | Stop | Target | R:R | $ in |
   $ risk | $ reward | Why`.
   - **Do**: `BUY NOW` or `WAIT` (resting limit).
   - **Now**: the latest price.
   - **Why**: 10 words at most, giving the setup plus the one risk that
     matters.
   - Under the table, one line: `If all fill: $X in, $Y at risk.`
   - Market-open: add `(changed)` to Why when a level or verdict differs
     from pre-market.
3. **Skipped**: one line, `SYM (reason in ≤5 words), …`. List only names
   the reader might expect: earlier candidates and the top day-trade names.
4. **Watch out**: up to 3 bullets, only if a point changes a decision. For
   example: earnings inside the hold, an unverified headline, or a data gap
   that weakens the call ("tape score partial: Yahoo rate-limited"). Take
   data gaps from `lib.yahoo.problems()` at the end of the run rather than
   guessing; a market scan served by TradingView is not a gap.
   Leave this section out when there's nothing.
5. **Footer**: one small line, e.g. `No broker: research only, holdings not
   checked, sized from $<account.size_usd> · data: yfinance · full report:
   output/reports/<file> in the cloud session.`

Leave these out of the email:
- the scan, dip-reversion and social boards
- swing-gate counts
- market background prose
- data-notes paragraphs
- chart paths
- skips and candidates with no action

## The report file

Write it to `lib.desk.report_path(routine)` in Markdown. It holds the email
content above, then `## Details` with the skill's full boards and tables, and
the chart paths, for anyone who wants the reasoning.

## Sending it (Gmail connector)

Send with the Gmail connector's `send_message` to the address given in the
run's prompt (never write the address into the repo):

- `subject`: `lib.desk.report_subject(routine, headline)`, where `headline`
  is a short count such as `"0 buy now, 5 wait"` or `"nothing to place"`.
  Local sessions find the report by the subject prefix.
- `htmlBody`: the email as simple HTML (one table, short lists, no
  headings beyond the section names). `body`: a plain-text version (no
  Markdown).
- `attachments`: charts for the **action items only**, in table order, up
  to 5. Attach each as a file reference `sha256:<hash>:<absolute path>`
  (`shasum -a 256 <file>`), with `filename` = the file's name and
  `mimeType: image/png`.
- Attach the run log as **`runlog.jsonl`** (`mimeType: application/x-ndjson`;
  path from `.venv/bin/python -m lib.runlog path`). The Saturday review reads
  these to find failed steps, data problems and missing runs.
- Also attach **`picks.json`** (`mimeType: application/json`): one object
  per action-item row in the `lib.scorecard` format — `date`, `sym`, `kind`
  (`day` / `dip` / `swing`), `limit`, `stop`, `target`, `src`
  (`premarket` / `market-open`), `tape`, `time_et` (the run time), and
  `day_stop` for a day trade with an intraday exit. The Saturday
  `/suggestion-review` reads these instead of re-parsing the email text.

If the Gmail connector isn't available, the run's own session (Claude app →
Code) still holds the full report.

## Picking up a cloud report in a local session

At the start of a local `/market-open` (or whenever the user asks for
"today's research"), if `lib.desk.report_path("premarket-research")` doesn't
exist, look for the cloud email: Gmail `search_threads` with
`subject:"<cloud.report_subject_prefix>" newer_than:1d`, then `get_thread`.
Save its text to that report path and use its candidates as the morning
shortlist. Then the local session can do what the cloud couldn't: holdings
review, orders with approval, exit scan.

## Saturday suggestion review (cloud)

`/suggestion-review` runs as a cloud scheduled task on Saturday evening. It
reads the week's desk emails (Gmail), replays every suggestion with
`lib.scorecard`, and emails the scorecard with `picks.json` attached (the next
week's run reads those attachments as its 4-week history, since cloud runs keep
no files). Plumbing fixes and any evidence-backed rule change go on a
`claude/suggestion-review-<date>` branch with a pull request; it is never merged
by the run. No market-hours gate: Saturday has no session, so `cloud_window`
does not apply.

## Run logs in cloud runs

After the window gate passes, a cloud run opens its log with
`.venv/bin/python -m lib.runlog start <routine> --mode cloud`, logs each skill step,
and closes it with `lib.runlog end ok|error "<headline>"` **before** sending the
email, so the attached `runlog.jsonl` is complete. A run that stops at the window
gate logs nothing (the other daily fire covers the window).

**Finding the morning email:** search with `includeTrash: true`. A pre-market email
that was deleted (Dec 16 went to Trash) is still the morning's shortlist.
