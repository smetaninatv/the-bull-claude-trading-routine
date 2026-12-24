---
name: suggestion-review
description: Weekly suggestion review (Saturday evening, also on demand). Collects the week's trade suggestions from the desk's pre-market and market-open emails, replays each against real 5-minute prices (would it have filled, hit its target or its stop?), explains what worked, what didn't and why, re-scores the same picks under alternative stop/dip rules, emails the report, and proposes skill/code/config improvements on a branch + pull request for the user to approve (never merged by this skill).
---

# Suggestion review

Goal: learn from the desk's own suggestions — the ones the user did NOT necessarily
take. This is not the P&L review of real trades (that is `/weekly-review`).

Read [docs/STRATEGY.md](../../../docs/STRATEGY.md) first. Tool: `lib.scorecard`
(replay rules are in its docstring — quote them in the report).

## 1. Window

The trading week that ends at the time of the run, in US/Eastern: Monday 00:00 ET
of this week through now. On demand mid-week, it is Monday → today. If the user
names a range, use it.

## 2. Collect the suggestions → picks JSON

Source of truth = the desk emails (the cloud runs leave no files behind):

- Gmail `search_threads`: `subject:"[Trading desk]" after:<monday yyyy/mm/dd> -subject:TEST`
  (prefix from `lib.desk.report_subject`), then `get_thread` on every
  **Premarket research** and **Market open** email.
- Locally, also read `output/journal.md` for ad-hoc suggestions in the window
  (src `ad-hoc`, `time_et` = when it was made).

Each desk email attaches a `picks.json` of its action items (docs/CLOUD.md):
download it (`download_gmail_attachment`) and use it as is. Only for an email
without one, build the picks from its ACTION ITEMS text — for every row write one pick:
`{"date", "sym", "kind", "limit", "stop", "target", "src", "tape"}` plus
`"day_stop"` for day trades that state an intraday exit, `"time_et"` when the
email gives a run time.
- `src`: `market-open` or `premarket` (from the subject).
- `kind`: `day` if the row/email says day trade; `dip` if the reason is a
  dip-reversion (down X%, higher low, reversion, oversold); else `swing`.
- `tape`: the "tape N/10" score in that email's headline.
- `lib.scorecard.dedupe` keeps one pick per (date, sym), preferring market-open;
  a premarket pick that market-open dropped stays and is replayed as if placed
  at the open (the user may have placed it).

Save to `output/reviews/<run date>-picks.json`.

**History for rule changes:** also load the picks of the previous 3 weeks — from the
`picks.json` attachments of earlier **Suggestion review** emails (Gmail
`download_gmail_attachment`), or locally from `output/reviews/*-picks.json`. Write
the combined 4-week file to `output/reviews/<run date>-picks-4w.json`.

## 3. Replay and score

```bash
.venv/bin/python -m lib.scorecard output/reviews/<date>-picks.json \
    --md output/reviews/<date>-scorecard.md --csv output/reviews/<date>-scorecard.csv --no-whatif
.venv/bin/python -m lib.scorecard output/reviews/<date>-picks-4w.json \
    --md output/reviews/<date>-scorecard-4w.md
```

The first is this week; the second (with the what-if table) is the evidence base
for any rule change. Results: TARGET / STOP / OPEN (marked at last price) /
CLOSE (day) / NO FILL (with how far price ran above the limit).

## 4. Explain it

For this week, three short lists, each line `SYM date: result, R — why`:
- **Worked** (target hit, or open and up).
- **Didn't** (stopped, or open and down). Say if it **recovered after the stop**
  (`now_vs_fill%` > 0) — a stop-width problem, not a bad pick.
- **Never filled** — how far it ran (`ran_above_limit_pct`). A winner we missed
  because the limit sat too far below price is a finding, not a non-event.

Then **Why** — at most 5 bullets, each tied to numbers in the tables. Look for:
- limit distance below price at email time vs fill rate and R (`dist%`);
- stops that a normal day's range hit (compare to daily ATR%) and recovered;
- dip vs swing vs day results; market-open's drops of premarket picks — right or wrong;
- picks repeated across days; data gaps the emails flagged ("Watch out" lines).

## 5. Improve skills and code

Two kinds of change, handled differently:

1. **Plumbing fixes** (a parsing bug, a data source failing, a wrong column, the
   scorecard itself): fix it, with a short test run.
2. **Trading rules** (anything in `config/*.yaml`, `docs/STRATEGY.md`, or the rule
   text of a skill): propose only when the 4-week evidence supports it:
   - at least 15 filled picks in the 4-week file;
   - the change beats the current rules (`current=True` row of the what-if) by
     **≥ 2R in total**, and still beats it with the single best trade removed;
   - one change per rule, stated with the before/after numbers.
   Otherwise write "no rule change: not enough evidence" and say what to watch.

**Always** (even with no other change): add this week's picks to the frozen eval
set so CI can score future rule changes against them —
`evals/picks/<monday>_to_<friday>.json` (the deduped picks), then
`.venv/bin/python evals/strategy/refresh_bars.py` to freeze their price bars, then
`.venv/bin/python -m pytest tests -q` (must pass). The PR's `strategy-eval` check then
shows the current rules' result on the grown set.

All changes go on a branch `claude/suggestion-review-<date>` with a pull request
(title "Suggestion review <date>: …", body = the evidence table). **Never merge it,
never push to main** — the user approves rule changes (CLAUDE.md invariants). If
`gh` is unavailable, push the branch and put the compare URL in the email.
Respect every CLAUDE.md invariant: no change may weaken approvals, the live-account
guard, `no_exit_at_loss`, or the catastrophic stop without the user asking.

## 6. Report

Email (Gmail `send_message` to the user's own address; cloud: same as other routines):
- Subject: `lib.desk.report_subject("suggestion-review", headline)`,
  headline like `+2.1R this week · 3 worked, 2 didn't, 4 never filled`.
- Body, in this order, short:
  1. Headline line (week total R, fills / suggestions, targets / stops / open).
  2. **Worked**, **Didn't**, **Never filled** lists (step 4).
  3. **Why** (≤ 5 bullets).
  4. **Changes**: the PR link and one line per change, or "none" and why.
  5. Footer: replay rules in one line (5-min bars from email time, limits rest
     `orders.stale_entry_sessions` sessions, stop counted first on a shared bar,
     regular hours only, open trades at last price) and "R = risk per trade".
- Attach `<date>-picks.json` (next week's history) and `<date>-scorecard.md`.
- Save the same body to `output/reviews/<date>-suggestion-review.md`.

Locally, also show the report in the session. Record nothing in the trade log:
these are hypothetical trades.
