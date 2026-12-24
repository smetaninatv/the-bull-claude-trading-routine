"""Weekly cleanup deletes only what is old, never the trade record."""
import datetime as dt
import json
import os

from lib import cleanup


def _touch(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)


def test_cleanup_respects_retention_and_protected_files(tmp_path):
    out = tmp_path / "output"
    for name in ("journal.md", "journal.db", "account_equity.json", "market_hours.json", "desk_runs.json"):
        _touch(str(out / name))
    _touch(str(out / "runs" / "2026-10-01" / "market-open-094500.jsonl"))   # old
    _touch(str(out / "runs" / "2026-12-20" / "market-open-094500.jsonl"))   # recent
    _touch(str(out / "reviews" / "2026-10-03-picks.json"), "[]")            # old suggested trades
    _touch(str(out / "reviews" / "2026-12-19-picks.json"), "[]")
    _touch(str(out / "charts" / "2026-11-01" / "AAA.png"))
    _touch(str(out / "reports" / "2026-11-02-premarket-research.md"))
    _touch(str(out / "runs" / "current.json"), json.dumps({"path": "/nope/gone.jsonl"}))
    items = cleanup.plan(root=str(tmp_path), today=dt.date(2026, 12, 26))
    gone = {os.path.relpath(i["path"], tmp_path) for i in items}
    assert gone == {"output/runs/2026-10-01", "output/reviews/2026-10-03-picks.json",
                    "output/charts/2026-11-01", "output/reports/2026-11-02-premarket-research.md",
                    "output/runs/current.json"}
    cleanup.apply_plan(items)
    for name in ("journal.md", "journal.db", "account_equity.json", "market_hours.json", "desk_runs.json"):
        assert (out / name).exists()
    assert (out / "runs" / "2026-12-20").exists() and (out / "reviews" / "2026-12-19-picks.json").exists()


def test_cleanup_evals_keeps_bars_still_used(tmp_path):
    picks = tmp_path / "evals" / "picks"; bars = tmp_path / "evals" / "strategy" / "bars"
    _touch(str(picks / "2026-08-03_to_2026-08-07.json"), json.dumps([{"sym": "OLD"}, {"sym": "BOTH"}]))
    _touch(str(picks / "2026-12-21_to_2026-12-24.json"), json.dumps([{"sym": "NEW"}, {"sym": "BOTH"}]))
    for s in ("OLD", "BOTH", "NEW", "SPY"):
        _touch(str(bars / f"{s}_1d.csv.gz"))
    items = cleanup.plan(root=str(tmp_path), today=dt.date(2026, 12, 26), evals=True)
    gone = {os.path.basename(i["path"]) for i in items}
    assert gone == {"2026-08-03_to_2026-08-07.json", "OLD_1d.csv.gz"}


def test_autorun_log_trimmed(tmp_path, monkeypatch):
    log = tmp_path / "output" / "autorun.log"
    _touch(str(log), "".join(f"line {i}\n" for i in range(2500)))
    assert cleanup.trim_autorun(root=str(tmp_path), apply=True) == 500
    assert open(log).read().splitlines()[0] == "line 500"
