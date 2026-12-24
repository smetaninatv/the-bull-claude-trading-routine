"""Weekly housekeeping: delete old logs, temp files and stored suggestions.

Runs after the Saturday suggestion review (and as the local `housekeeping`
routine). Retention comes from `housekeeping:` in config/strategy.yaml.

  python -m lib.cleanup                 # dry run: list what would go
  python -m lib.cleanup --apply         # delete it
  python -m lib.cleanup --apply --evals # also prune evals/picks + bars in the repo (commit on a PR)

Deletes: output/runs/<date>/ run logs, output/reviews/ (suggested-trade picks,
scorecards, review copies, downloaded run logs), output/reports/,
output/charts/<date>/, stale output/runs/current.json, the tail of
output/autorun.log beyond N lines, __pycache__/.pytest_cache/.ruff_cache and
agent-eval temp folders. With --evals: evals/picks/*.json older than
keep_eval_picks_weeks and bars no remaining pick needs.
Never: journal.md/.db, account_equity.json, market_hours.json,
desk_runs.json, config/, .venv/.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import sys
import tempfile

from lib import clock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROTECTED = {"journal.md", "journal.db", "account_equity.json", "market_hours.json",
             "desk_runs.json", ".gitkeep"}
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _cfg():
    from lib.config import load_strategy
    d = {"keep_run_logs_days": 35, "keep_reviews_days": 35, "keep_reports_days": 28,
         "keep_charts_days": 28, "keep_eval_picks_weeks": 12, "autorun_log_max_lines": 2000,
         "temp_max_age_days": 7}
    d.update(((load_strategy() or {}).get("housekeeping") or {}))
    return d


def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(path) for f in fs)


def _day(path):
    """The date in a file/dir name (YYYY-MM-DD), else its modification date."""
    m = DATE_RE.search(os.path.basename(path.rstrip("/")))
    if m:
        try:
            return dt.date.fromisoformat(m.group(1))
        except ValueError:
            pass
    return dt.date.fromtimestamp(os.path.getmtime(path))


def plan(root=ROOT, today=None, evals=False):
    """List of {path, what, reason, bytes} to delete (nothing is deleted here)."""
    c = _cfg()
    today = today or clock.today_et()
    out_dir = os.path.join(root, "output")
    items = []

    def old(path, days, what):
        age = (today - _day(path)).days
        if age > days and os.path.basename(path) not in PROTECTED:
            items.append({"path": path, "what": what, "reason": f"{age} days old (keep {days})",
                          "bytes": _size(path)})

    for d in glob.glob(os.path.join(out_dir, "runs", "*")):
        if os.path.isdir(d):
            old(d, c["keep_run_logs_days"], "run logs")
    cur = os.path.join(out_dir, "runs", "current.json")
    if os.path.exists(cur):
        try:
            meta = json.load(open(cur))
            if not os.path.exists(meta.get("path", "")):
                items.append({"path": cur, "what": "run-log pointer", "reason": "points at a deleted log",
                              "bytes": _size(cur)})
        except Exception:
            pass
    for f in glob.glob(os.path.join(out_dir, "reviews", "*")):
        old(f, c["keep_reviews_days"], "suggestion review (picks, scorecards, run logs)")
    for f in glob.glob(os.path.join(out_dir, "reports", "*")):
        old(f, c["keep_reports_days"], "routine report")
    for d in glob.glob(os.path.join(out_dir, "charts", "*")):
        old(d, c["keep_charts_days"], "charts")

    tmp_days = c["temp_max_age_days"]
    for pattern in ("**/__pycache__", ".pytest_cache", ".ruff_cache"):
        for d in glob.glob(os.path.join(root, pattern), recursive=True):
            if ".venv" in d.split(os.sep):
                continue
            age = (today - dt.date.fromtimestamp(os.path.getmtime(d))).days
            if age > tmp_days:
                items.append({"path": d, "what": "cache", "reason": f"{age} days old", "bytes": _size(d)})
    for d in glob.glob(os.path.join(tempfile.gettempdir(), "agent-evals-*")):
        age = (today - dt.date.fromtimestamp(os.path.getmtime(d))).days
        if age > tmp_days:
            items.append({"path": d, "what": "agent-eval temp folder", "reason": f"{age} days old",
                          "bytes": _size(d)})

    if evals:
        items += _plan_evals(root, today, c["keep_eval_picks_weeks"])
    return items


def _plan_evals(root, today, weeks):
    items, keep_syms = [], set()
    cutoff = today - dt.timedelta(weeks=weeks)
    files = sorted(glob.glob(os.path.join(root, "evals", "picks", "*.json")))
    for f in files:
        dates = DATE_RE.findall(os.path.basename(f))
        last = dt.date.fromisoformat(dates[-1]) if dates else _day(f)
        picks = json.load(open(f, encoding="utf-8"))
        if last < cutoff and len(files) > 1:
            items.append({"path": f, "what": "frozen eval picks", "reason": f"ends {last}, older than {weeks} weeks",
                          "bytes": _size(f)})
        else:
            keep_syms |= {p["sym"].upper() for p in picks}
    keep_syms |= {"SPY", "QQQ", "^VIX"}
    for b in glob.glob(os.path.join(root, "evals", "strategy", "bars", "*.csv*")):
        sym = os.path.basename(b).rsplit("_", 1)[0].upper()
        if sym not in keep_syms:
            items.append({"path": b, "what": "frozen eval bars", "reason": f"no kept pick uses {sym}",
                          "bytes": _size(b)})
    return items


def trim_autorun(root=ROOT, apply=False):
    path = os.path.join(root, "output", "autorun.log")
    n = int(_cfg()["autorun_log_max_lines"])
    if not os.path.exists(path):
        return 0
    lines = open(path, encoding="utf-8", errors="replace").readlines()
    if len(lines) <= n:
        return 0
    if apply:
        open(path, "w", encoding="utf-8").writelines(lines[-n:])
    return len(lines) - n


def apply_plan(items):
    freed = 0
    for it in items:
        p = it["path"]
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.exists(p):
                os.remove(p)
            freed += it["bytes"]
        except OSError as e:
            it["error"] = str(e)
    return freed


def to_markdown(items, trimmed, applied):
    verb = "Deleted" if applied else "Would delete"
    total = sum(i["bytes"] for i in items)
    lines = [f"**{verb} {len(items)} item(s), {total / 1e6:.1f} MB**"
             + (f"; autorun.log trimmed by {trimmed} lines" if trimmed else ""), ""]
    if items:
        lines += ["| What | Path | Why |", "|---|---|---|"]
        lines += [f"| {i['what']} | {os.path.relpath(i['path'], ROOT) if i['path'].startswith(ROOT) else i['path']} | "
                  f"{i['reason']}{' — ERROR ' + i['error'] if i.get('error') else ''} |" for i in items]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Weekly cleanup of logs, temp files and old suggestions")
    ap.add_argument("--apply", action="store_true", help="delete (default: dry run)")
    ap.add_argument("--evals", action="store_true", help="also prune evals/picks + bars in the repo")
    a = ap.parse_args(argv)
    items = plan(evals=a.evals)
    trimmed = trim_autorun(apply=a.apply)
    if a.apply:
        apply_plan(items)
    md = to_markdown(items, trimmed, a.apply)
    print(md)
    return items, trimmed


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    from lib import runlog
    with runlog.script("cleanup", sys.argv[1:]) as _log:
        _items, _trimmed = main()
        _log.result = (f"{'deleted' if '--apply' in sys.argv else 'would delete'} {len(_items)} item(s), "
                       f"{sum(i['bytes'] for i in _items) / 1e6:.1f} MB")
