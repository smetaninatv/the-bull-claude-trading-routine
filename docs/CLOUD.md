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
| Available funds / buying power | `account_value(...)` | not known; size from `account.size_usd` and say so |
| Sizing | `lib.config.position_size` | same (it uses `account.size_usd`) |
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

## The report

Write it to `lib.desk.report_path(routine)` in Markdown, with exactly these
sections:

- `## Summary` — first line `NO BROKER — research only (holdings not checked)`
  or the account mode; then the tape read and the number of action items.
- `## Results` — the skill's boards and tables, concise.
- `## Action items` — numbered; each says exactly what to do: symbol, side,
  shares, limit entry, stop, target, R:R, $ deployed, $ at risk, reward, and
  why. For market-open: **buy now / wait for <level> / skip** per candidate.
  "None" if there are none.
- `## Charts` — one chart path per line.

## Sending it (Gmail connector)

Send with the Gmail connector's `send_message` to the address given in the
run's prompt (never write the address into the repo):

- `subject`: `lib.desk.report_subject(routine)` — local sessions find the
  report by it.
- `htmlBody`: the report as simple HTML (headings, tables, lists); `body`:
  a plain-text version (no Markdown).
- `attachments`: up to 8 chart PNGs as file references
  `sha256:<hash>:<absolute path>` (`shasum -a 256 <file>`), `filename` = the
  file's name, `mimeType: image/png`.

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
