---
name: weekly-review
description: Weekly review (~22:15 CET Friday / after US close). Aggregates the week's performance, rule hit-rate, best/worst trades, and process observations, then proposes concrete adjustments to pins, rules, or risk settings for next week.
---

# Weekly review routine

Goal: turn a week of journal entries into lessons and concrete tweaks.

## Run log (every run)

Record this run's steps and results with `lib.runlog` (see its docstring):
- First: `.venv/bin/python -m lib.runlog start weekly-review` (`--mode cloud` in a cloud run).
- After each numbered step: `.venv/bin/python -m lib.runlog step "<step no. + name>" ok|warn|error|skip "<one-line result>"` —
  `warn` for degraded data, `skip` for a step that didn't apply, `error` for a step that failed.
- Last: `.venv/bin/python -m lib.runlog end ok|error "<the headline result>"`.
- Broker connections, orders, the profit lock and data problems are logged by the code itself.
- Cloud runs attach the log (`.venv/bin/python -m lib.runlog path`) to their email as `runlog.jsonl`.

## Steps

1. **Connect** (for current account value / open positions) and pull the week's trades: `lib.journal.trades_since(<Monday 00:00 ISO>)`.
2. **Compute weekly stats:** number of trades, win rate, average win vs. average loss, expectancy, largest drawdown, total P&L ($ and %), day vs. swing breakdown.
3. **Rule performance.** Which shortlist rules produced winners vs. losers? Where did discretionary overrides help or hurt? Did risk limits ever bind?
4. **Best & worst trades** with charts — what was right/wrong about each, in hindsight.
5. **Propose adjustments** (do NOT auto-apply — recommend and let the user edit):
   - `config/watchlist.txt`: optional pins to add/drop (the universe is otherwise dynamic).
   - shortlist rules: thresholds to tighten/loosen.
   - `config/risk.yaml`: sizing or limit changes if warranted.
6. **Write the review** to the journal and **report** it with charts and a short "focus for next week" list.
7. **Update the monthly performance tracker (once per calendar month).** Check `lib.journal.perf_rows()`; if the latest snapshot is from a previous month (or it's the last Friday of the month), log a new one: `lib.journal.log_perf(<ISO ts>, <YYYY-MM-DD>, <current NetLiq>, <SPY close>, note=...)`, then `lib.journal.write_perf_report()` to refresh `output/performance.md`. Report the "am I on track?" line — cumulative return vs SPY vs the +1–2%/month target band. This is the honest scoreboard; don't skip it on a losing month.

Frame everything against the plan: process quality first, P&L second.
