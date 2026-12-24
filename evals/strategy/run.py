"""Strategy eval: score the frozen picks under the CURRENT rules, offline.

Uses the cached bars in evals/strategy/bars (fixture mode, no network) and
every evals/picks/*.json. Prints/writes a JSON result:
  {"all": {...}, "holdout": {...}, "by_week": {...}}
`holdout` = the most recent week, which rule tuning must not look at (judge a
change by it, not only by the full set). Compare two results with --compare.

  python evals/strategy/run.py --out head.json
  python evals/strategy/run.py --compare base.json head.json   # markdown table
"""
import argparse
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _stats(df):
    f = df[df["R"].notna()] if "R" in df else df.iloc[0:0]
    return {"suggestions": int(len(df)), "fills": int(len(f)),
            "total_R": round(float(f["R"].sum()), 2) if len(f) else 0.0,
            "stops": int((f["result"] == "STOP").sum()) if len(f) else 0,
            "targets": int((f["result"] == "TARGET").sum()) if len(f) else 0,
            "wins": int((f["R"] > 0).sum()) if len(f) else 0,
            "skipped": int(df["result"].astype(str).str.startswith("SKIP").sum()) if len(df) else 0}


def run(root=ROOT):
    os.environ.setdefault("TRADING_DATA", "fixture")
    os.environ.setdefault("TRADING_FIXTURE_DIR", os.path.join(root, "evals", "strategy"))
    picks = []
    for f in sorted(glob.glob(os.path.join(root, "evals", "picks", "*.json"))):
        picks += json.load(open(f, encoding="utf-8"))
    last = max(p["date"] for p in picks)
    os.environ.setdefault("TRADING_NOW", f"{last}T16:00")
    sys.path.insert(0, root)
    import pandas as pd
    from lib import scorecard
    df = scorecard.current_rules(picks, end=None)
    df["week"] = pd.to_datetime(df["date"]).dt.to_period("W-FRI").astype(str)
    weeks = sorted(df["week"].unique())
    return {"all": _stats(df), "holdout": _stats(df[df["week"] == weeks[-1]]),
            "holdout_week": weeks[-1],
            "by_week": {w: _stats(df[df["week"] == w]) for w in weeks}}


def compare(base, head):
    rows = ["| | main | this PR | change |", "|---|---|---|---|"]
    for scope in ("all", "holdout"):
        for k in ("fills", "total_R", "stops", "wins", "skipped"):
            b, h = base[scope][k], head[scope][k]
            d = round(h - b, 2)
            rows.append(f"| {scope} · {k} | {b} | {h} | {'+' if d > 0 else ''}{d} |")
    verdict = ("**No change in strategy results.**" if base["all"] == head["all"] else
               f"**Total R {base['all']['total_R']} → {head['all']['total_R']}** over "
               f"{head['all']['suggestions']} frozen suggestions; holdout week "
               f"{head.get('holdout_week')}: {base['holdout']['total_R']} → {head['holdout']['total_R']}.")
    return verdict + "\n\n" + "\n".join(rows) + (
        "\n\n_Informational: ~30 fills a month is a small sample. Judge a rule change "
        "by the holdout week too, not only the total._")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--compare", nargs=2, metavar=("BASE", "HEAD"))
    a = ap.parse_args()
    sys.path.insert(0, ROOT)
    from lib import runlog
    _log = runlog.script("strategy-eval", sys.argv[1:]); _log.__enter__()
    if a.compare:
        print(compare(*(json.load(open(x)) for x in a.compare)))
    else:
        res = run()
        print(json.dumps(res, indent=1))
        if a.out:
            json.dump(res, open(a.out, "w"), indent=1)
        _log.result = f"total {res['all']['total_R']}R over {res['all']['fills']} fills"
    _log.__exit__(None, None, None)
