---
name: suggestion-review
description: Weekly suggestion review (Saturday evening, also on demand). Collects the week's trade suggestions from the desk's pre-market and market-open emails, replays each against real 5-minute prices (would it have filled, hit its target or its stop?), explains what worked, what didn't and why, re-scores the same picks under alternative stop/dip rules, analyses the week's run logs for failures and missing runs, fixes non-critical issues (PR merged after tests pass), and emails the report with critical fixes (orders, risk, trading rules) as PRs awaiting the user's approval.
---

# Suggestion review

Goal: learn from the desk's own suggestions — the ones the user did NOT necessarily
take. This is not the P&L review of real trades (that is `/weekly-review`).

Read [docs/STRATEGY.md](../../../docs/STRATEGY.md) first. Tool: `lib.scorecard`
(replay rules are in its docstring — quote them in the report).

## Run log (every run)

Record this run's steps and results with `lib.runlog` (see its docstring):
- First: `.venv/bin/python -m lib.runlog start suggestion-review` (`--mode cloud` in a cloud run).
- After each numbered step: `.venv/bin/python -m lib.runlog step "<step no. + name>" ok|warn|error|skip "<one-line result>"` —
  `warn` for degraded data, `skip` for a step that didn't apply, `error` for a step that failed.
- Last: `.venv/bin/python -m lib.runlog end ok|error "<the headline result>"`.
- Broker connections, orders, the profit lock and data problems are logged by the code itself.
- Cloud runs attach the log (`.venv/bin/python -m lib.runlog path`) to their email as `runlog.jsonl`.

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

## 4b. Run logs and issues

Analyse how the routines themselves ran this week, not only what they suggested.

- Collect the run logs: the `runlog.jsonl` attachment of every desk email in the
  window (`download_gmail_attachment` into `output/reviews/<date>-runlogs/<email date>-<routine>.jsonl`),
  plus local `output/runs/` when running locally.
- `.venv/bin/python -m lib.runreview --since <monday> --until <run date> --dir output/runs --dir output/reviews/<date>-runlogs --md output/reviews/<date>-runreview.md --json output/reviews/<date>-runreview.json`
- It flags: **critical** — order activity in a no-broker run, an order sent with no
  `approval` step logged, an automatic profit lock below cost; **major** — runs that
  never finished or ended in error, failed steps, missing scheduled runs, a data problem
  in 3+ runs; **minor** — slow runs, one-off data problems.
- Emails from before run logs existed have no attachment: note "no run log" for them
  rather than reporting a missing run.
- For each issue, read the evidence (the run log; locally also the cloud transcript via
  RemoteTrigger `get_run_log`) and write the **root cause** and a **proposed fix** in one
  line each.

## 4c. Time & cost per routine

Every run log's end record carries its duration, model calls, tokens (uncached input,
5-min / 1-hour cache writes, cache reads, output), web searches and API-equivalent cost
(`lib.usage`, prices in `config/usage.yaml`). Report them with the statistics rules in
docs/TESTING.md § Run statistics:

- Download the run logs of this week AND the previous week (for week-over-week), then
  `.venv/bin/python -m lib.runstats --since <monday> --until <run date> --prev-since <previous monday> --dir output/runs --dir output/reviews/<date>-runlogs --md output/reviews/<date>-runstats.md --json output/reviews/<date>-runstats.json`
  (locally add `--evals <latest agent-eval results.json>` when one exists).
- Read it like this: the **median** is the typical run; **p90** (or max when n < 5) is the
  tail; **total and mean** cost are what was spent; **cost per ok run** is the efficiency
  number. Say n every time. Don't claim a week-over-week change below 3 runs a week.
- Flag in the report: outliers (modified z > 3.5) with their run ids and the step that
  took the time; a routine whose median cost or time rose > 25% week over week with
  n ≥ 3 on both sides; a cache-read share below 80% (a prompt or context change is
  probably breaking the cache); unpriced models (update `config/usage.yaml`).
- Cost or time fixes follow §5: making a slow step faster in allowlisted code is
  non-critical; changing a skill, model or schedule needs the user's approval.

## 5. Improve skills and code

**Which fixes need the user's approval.** Classify every fix before touching anything:
- **Critical — ask first, never apply on your own:** anything in `lib/ibkr.py` order
  paths, `config/risk.yaml`, sizing (`lib.config.position_size`, `stop_plan`), the
  approval / live-account / `no_exit_at_loss` / catastrophic-stop invariants, and any
  trading rule (`config/strategy.yaml`, `docs/STRATEGY.md`, rule text in a skill).
  Put each on its own branch `claude/needs-approval-<date>-<slug>`, open a PR with the
  label `needs-approval` and the evidence, and do **not** merge it. In the email, list
  it under **NEEDS YOUR APPROVAL** with the PR link and a yes/no question. Locally, ask
  the user (AskUserQuestion) instead.
- **Non-critical — fix it:** defined by a PATH ALLOWLIST, not by judgement:
  `lib.mergeguard.SELF_MERGE_ALLOW` (frozen eval data, cleanup /
  scorecard / health / Yahoo-layer code, a few test files, TESTING.md). Never
  the invariant tests, the guard, the run log / issue analysis (they hold the approval
  evidence), skills, rules text, config or order code. Fix on
  `claude/suggestion-review-<date>`, add or update a test, run
  `.venv/bin/python -m pytest tests -q`, open the PR. Merge it yourself ONLY if
  `.venv/bin/python -m lib.mergeguard origin/main...HEAD` prints OK **and** the PR's
  `fast-checks` and `merge-guard` checks pass. Never use `gh pr merge --admin` or any
  other override; if GitHub says the PR is blocked, it waits for the user. Anything else — even a one-line change
  in `lib/indicators.py`, `lib/screener.py`, a skill or CI — is treated as critical.
  If `gh` can't merge from where you run, leave it open and say "ready to merge
  (non-critical, merge-guard OK)".



Two kinds of change, handled differently:

1. **Plumbing fixes** (non-critical, see above): fix, test, PR, merge once
   `fast-checks` pass.
2. **Trading rules** (critical, see above): propose only when the 4-week evidence
   supports it, on a `needs-approval` PR:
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

Non-critical changes (fixes, this week's picks and bars) go on
`claude/suggestion-review-<date>` (PR title "Suggestion review <date>: …"); critical
ones on their own `needs-approval` PRs. **Never push to main, and never merge a
critical PR** — the user approves those (CLAUDE.md invariants). If `gh` is
unavailable, push the branches and put the compare URLs in the email.
Respect every CLAUDE.md invariant: no change may weaken approvals, the live-account
guard, `no_exit_at_loss`, or the catastrophic stop without the user asking.

## 5b. Clean up (after the fixes)

Once the fixes are committed and the report files are written:
- On the review's own PR branch: `.venv/bin/python -m lib.cleanup --evals --apply`
  prunes `evals/picks/*.json` older than `housekeeping.keep_eval_picks_weeks` and the
  bars no kept pick needs; commit that with the week's picks (non-critical).
- Locally (not in the cloud, where the workspace is thrown away): also
  `.venv/bin/python -m lib.cleanup --apply` for old run logs, stored picks and
  scorecards, reports, charts, caches and temp folders (`housekeeping:` in
  config/strategy.yaml). On the laptop the desk also runs the `housekeeping`
  routine weekly.
- Put the one-line cleanup result in the report's footer.

## 6. Report

Email (Gmail `send_message` to the user's own address; cloud: same as other routines):
- Subject: `lib.desk.report_subject("suggestion-review", headline)`,
  headline like `+2.1R this week · 3 worked, 2 didn't, 4 never filled`.
- Body, in this order, short:
  1. Headline line (week total R, fills / suggestions, targets / stops / open).
  2. **Worked**, **Didn't**, **Never filled** lists (step 4).
  3. **Why** (≤ 5 bullets).
  4. **Run log & issues**: runs per routine and how they ended, then the issue
     table from `lib.runreview` (severity · issue · root cause · fix).
  5. **Time & cost**: the `lib.runstats` table (routine · runs · time median/p90 · cost
     median/p90/total · cost per ok run · tokens per run · cache-read share · Δ vs last
     week), the week's total, outliers and the slowest steps. Label costs
     "API-equivalent (subscription)".
  5b. **Fixed**: the merged non-critical PR(s), one line per fix.
  6. **NEEDS YOUR APPROVAL**: one line per critical fix: what, why, PR link,
     and the question ("Approve? reply yes/no or merge/close the PR"). Omit if none.
  7. **Rule changes**: the evidence-backed rule PR, or "none" and why.
  8. Footer: replay rules in one line (5-min bars from email time, limits rest
     `orders.stale_entry_sessions` sessions, stop counted first on a shared bar,
     regular hours only, open trades at last price) and "R = risk per trade".
- Attach `<date>-picks.json` (next week's history), `<date>-scorecard.md`,
  `<date>-runreview.md`, `<date>-runstats.md` and this run's own `runlog.jsonl`.
- Save the same body to `output/reviews/<date>-suggestion-review.md`.

Locally, also show the report in the session. Record nothing in the trade log:
these are hypothetical trades.
