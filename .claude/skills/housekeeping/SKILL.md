---
name: housekeeping
description: Weekly cleanup (Saturday afternoon/Sunday, after the cloud suggestion review, or when the desk says it's due). Deletes old run logs, stored suggested-trade picks and scorecards, reports, charts, caches and temp folders per `housekeeping:` in config/strategy.yaml, and trims the autorun log. Never touches the journal or trade log.
---

# Housekeeping routine

Goal: keep `output/` and temp files from growing forever, without losing anything
the routines still need (the Saturday review reads 4 weeks of run logs and picks).

## Run log (every run)

- First: `.venv/bin/python -m lib.runlog start housekeeping`
- Last: `.venv/bin/python -m lib.runlog end ok "<what was deleted>"`
- The cleanup tool logs its own result as a step.

## Steps

1. **Dry run:** `.venv/bin/python -m lib.cleanup`. Read the list. It must contain
   only old run logs, old `output/reviews/` files (picks = suggested trades, scorecards,
   downloaded run logs), old reports and charts, caches and agent-eval temp folders.
   If anything else appears (the journal, `account_equity.json`, config), STOP: that's
   a bug — report it, delete nothing.
2. **Apply:** `.venv/bin/python -m lib.cleanup --apply`. Deleting local logs and temp
   files is routine (no approval needed); it never touches orders or the trade record.
3. **Record:** `.venv/bin/python -c "from lib.desk import record_run; record_run('housekeeping')"`.
4. **Report** in one line: items and MB deleted, and the oldest date kept per folder.

Pruning the frozen eval set in the repo (`--evals`) is done by the Saturday
suggestion review on its PR, not here.
