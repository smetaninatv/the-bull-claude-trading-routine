# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

**trading-routine** is a set of Claude Code skills for day/swing trading US
equities through **Interactive Brokers** (`ib_async`). Each skill runs the
Python tools in `lib/` to research, chart and prepare orders. **Human-in-the-loop:**
Claude prepares orders; nothing that opens, closes or re-prices a trade is sent
without the user's explicit OK.

**All trading rules live in [`docs/STRATEGY.md`](docs/STRATEGY.md)** — read it
before changing trading logic. Thresholds live in `config/risk.yaml` and
`config/strategy.yaml`; docs and skills cite the config keys rather than
copying numbers.

## Invariants (do not change without asking the user)

- **Approval:** orders are built with `transmit=False` and sent via
  `lib.ibkr.transmit(...)` only after the user approves each one. The only
  automatic actions are de-risking ones: raising a stop, the in-profit OCA
  lock, and placing a profit-lock stop on an in-profit position that has no
  stop. A position with no stop gets none while it is below avg cost (user
  rule).
- **Paper or live** is decided by the Gateway login (paper = `DU…`, live =
  `U…`), not the port. `connect()` accepts live only when
  `account.allow_live: true` in `config/risk.yaml` (enabled by the user). On a live account, every approval ask must start with
  **LIVE — real money** (`lib.ibkr.account_mode(ib)`). Never flip
  `allow_live` yourself. Gateway API port here is `4001`
  (`lib.ibkr.DEFAULT_PORT`).
- **Sizing** always goes through `lib.config.position_size(...)`, sized off the
  stop that will actually be honored (normally the catastrophic floor).
  The account size is the live IBKR net liquidation (USD, saved by
  `connect()`), falling back to `account.size_usd` with no broker.
- **Entries** are non-marketable limits at a pullback level — never at or above
  market. Use `prepare_entry()` (entry + catastrophic stop, no fixed target)
  by default.
- **Catastrophic stop** (user-mandated): always compute and offer it
  (`lib.config.stop_plan`: the wider of the % floor and an ATR multiple; skip
  the trade when it's wider than `limits.catastrophic_stop_max_pct`);
  the user may decline per trade — then build without it and note the open
  downside once.
- **`no_exit_at_loss`** (user-mandated): never propose a loss-realizing exit
  above the catastrophic floor. See STRATEGY §5.
- **Universe** is fully dynamic (`lib.screener.dynamic_universe()` + holdings);
  no hardcoded watchlist. `config/watchlist.txt` is an optional pin list.
- **Decision style:** rules build the shortlist and enforce limits; Claude adds
  judgment (news, catalyst, chart read) before recommending.
- **Runtime:** user's laptop, not always on → skills are triggered manually.
  Don't assume a run happened on schedule. Exception: `premarket-research`
  and `market-open` (and the Saturday `suggestion-review`) also run as
  **cloud scheduled tasks** in no-broker mode
  (`lib.ibkr.broker_available()` False): research only, results emailed
  through the Gmail connector, no orders ever. See
  [`docs/CLOUD.md`](docs/CLOUD.md). A local session picks those results up
  from the email.
- **Time:** US equities, regular hours 9:30–16:00 ET. The real schedule —
  early closes, holidays, pre/post and overnight hours — comes from IBKR's
  published trading hours (`lib.hours`, cached in `output/market_hours.json`,
  refreshed on `connect()`); `config/strategy.yaml` `session:` holds only the
  standard fallback hours. **Never hardcode half days, holidays or session
  times** in skills, docs or code; ask `lib.realtime.session_at()` /
  `minutes_to_close()` / `is_early_close()`. User is in **CET**. Anchor
  schedule logic to US/Eastern and convert dynamically (US and EU DST differ).
- **Fill hours:** orders may fill outside regular hours and overnight
  (`orders.outside_rth`, `orders.overnight` in `config/strategy.yaml`; user
  rules).

## Schedule

| Routine | Skill | US Eastern | CET (approx) |
|---|---|---|---|
| Pre-market research | `/premarket-research` | 7:30 | ~13:30 |
| Market-open execution | `/market-open` | 9:30 (+30 min) | ~15:30 |
| Exit scan | `/exit-scan` | 9:30–16:00 — day trades every 5–15 min, swings hourly | ~15:30–22:00 |
| Daily summary | `/daily-summary` | after close | ~22:15 |
| Weekly review | `/weekly-review` | Fri after close | ~22:15 Fri |
| Suggestion review | `/suggestion-review` | Sat | ~19:00 Sat (cloud) |
| Housekeeping | `/housekeeping` | weekend, after the review | Sat/Sun (desk, local) |

The exit scan runs whenever a session is live (`lib.hours.LIVE_SESSIONS`:
pre, regular, post and overnight), not only in regular hours; the desk makes
it due in every live session. On an early-close day the regular close moves
up and the daily summary with it, as IBKR's schedule says. CET times shift
1 hour earlier in the weeks when only the US is on daylight time.

## Architecture

- `lib/ibkr.py` — connect, account values, positions/portfolio, `open_orders`
  (use this, not raw `openTrades()`), order builders (`prepare_entry`,
  `prepare_bracket`, `prepare_scaled_bracket`, `ratchet_lock_oca`), `transmit`.
- `lib/data.py` — IBKR historical/intraday bars (15-min delayed), IBKR scanner.
- `lib/realtime.py` — near-real-time intraday bars (Webull if
  `config/webull_creds.json`, else yfinance), `day_trade_conditions`,
  `premarket_movers`, `session_at` / `market_session`
  (`overnight`/`pre`/`open`/`post`), `market_closed_reason`,
  `is_early_close`, `minutes_to_close`. Use this, not `data.py`, for day-trade signals.
- `lib/screener.py` — Yahoo/TradingView-style discovery: `market_scan`,
  `discover`, `dynamic_universe`, `oversold_reversion`, bar fallback.
- `lib/yahoo.py` — Yahoo reliability: `retry()` / `heal()` (clears the bogus
  crumb yfinance caches after a 429), `tradingview_scan()` fallback for the
  market scan, `problems()` = what degraded this run (for the report).
- `lib/daytrade.py` — day-trade ranking (`scan`, `annotate`, `latest_headline`).
- `lib/indicators.py` — plain-pandas indicators (no pandas-ta: numba lacks
  Py 3.14), resistance/breakout, `level_ladder`, `entry_quality`,
  `reversion_quality`, stops (`ratchet_2bar_stop`, `day_trade_stop`,
  `noise_band`, `chart_target`).
- `lib/scalps.py` — the five 1-min scalp detectors + `detect_all`.
- `lib/sentiment.py` — `social_snapshot` (WSB / StockTwits / news VADER);
  context only, never a trigger.
- `lib/charts.py` — annotated `mplfinance` PNGs.
- `lib/journal.py` — markdown journal, SQLite trade log, monthly perf tracker.
- `lib/config.py` — load YAML/watchlist, `catastrophic_stop`, `position_size`.
- `lib/hours.py` — session schedule from IBKR's published trading hours
  (`refresh`, `session_at`, `rth_window`), with config fallback.
- `lib/scorecard.py` — replays the desk's emailed suggestions on 5-min bars
  (`replay`, `summarize`, `whatif` for alternative stop/dip rules); used by
  `/suggestion-review`, which proposes rule changes only as a PR.
- `lib/clock.py` — `now_et()` (frozen by `TRADING_NOW` in tests/evals); `lib/fakes.py` —
  fake Gateway + fixture data for tests and agent evals; `lib/health.py` — data-source check.
- `lib/runlog.py` — run log for every routine/script (steps, orders, data problems;
  `adhoc.jsonl` for orders outside a run); `lib/runreview.py` — weekly issue analysis.
- `lib/cleanup.py` — weekly cleanup of old logs, stored picks, reports, charts, temp files
  (`housekeeping:` in config/strategy.yaml); never the journal or trade log.
- `lib/usage.py` — tokens, time and API-equivalent cost of a run from Claude Code
  transcripts (prices: `config/usage.yaml`); `lib/runstats.py` — weekly per-routine stats
  (median/p90, outliers, week-over-week).
- `lib/desk.py` — `desk_status()` (which routine is due, from the ET clock +
  `output/desk_runs.json`) and `record_run()`; for cloud runs `cloud_window()`,
  `report_path()`, `report_subject()`. No IBKR connection.
- `.claude/skills/<routine>/SKILL.md` — the five routines (procedure only).
- `.claude/agents/trading-desk.md` — the desk agent: runs the due routine,
  then schedules the next check. Run as the main session
  (`claude --agent trading-desk`). Background subagents can't ask questions or
  schedule wakeups, so approvals need it to be the main session.
- `output/` — charts per run (`output/charts/<date>/`), `journal.md`/`.db`
  (git-ignored).

## Testing

See [docs/TESTING.md](docs/TESTING.md). Before committing: `.venv/bin/python -m pytest tests -q`
(safety invariants, units, docs-match-code). A new safety rule gets a test in
`tests/test_safety.py`; a new function or config key cited in a skill must exist
(the docs-contract test checks). Agent evals use the fake broker (`lib/fakes.py`).

## Conventions

- Every recommendation produces a saved chart, the rule that shortlisted it,
  and written reasoning, all recorded in the journal.
- `ib_async` is synchronous-style (it runs its own loop); follow the existing
  patterns in `lib/`, don't mix in raw asyncio.
- Setup and connection check: see [README](README.md#setup).
