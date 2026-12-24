"""Fetch and freeze price bars for every symbol in evals/picks (network).

Run after adding a week of picks (the Saturday suggestion review does this on
its PR branch), so the offline strategy eval in CI has data for them:

  .venv/bin/python evals/strategy/refresh_bars.py
Writes evals/strategy/bars/<SYM>_1d.csv.gz and <SYM>_5m.csv.gz (ET wall-clock).
Yahoo keeps ~60 days of 5-min bars, so run it within a few weeks of the picks.
"""
import datetime as dt
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

OUT = os.path.join(ROOT, "evals", "strategy", "bars")


def _save(df, sym, interval, intraday):
    df = df.dropna(how="all")
    if df.empty:
        return 0
    if intraday:
        df.index = df.index.tz_convert("US/Eastern").tz_localize(None)
    df = df.reset_index().rename(columns=lambda c: str(c).lower().replace("datetime", "date"))
    path = os.path.join(OUT, f"{sym.upper()}_{interval}.csv.gz")
    if os.path.exists(path):                         # keep older bars Yahoo no longer serves
        old = pd.read_csv(path, parse_dates=["date"])
        df = pd.concat([old, df]).drop_duplicates("date", keep="last").sort_values("date")
    df[["date", "open", "high", "low", "close", "volume"]].round(4).to_csv(path, index=False)
    return len(df)


def main():
    os.makedirs(OUT, exist_ok=True)
    picks = [p for f in glob.glob(os.path.join(ROOT, "evals", "picks", "*.json")) for p in json.load(open(f))]
    syms = sorted({p["sym"].upper() for p in picks} | {"SPY", "QQQ", "^VIX"})
    first = min(p["date"] for p in picks)
    end = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    d_start = (dt.date.fromisoformat(first) - dt.timedelta(days=420)).isoformat()
    m_start = max(first, (dt.date.today() - dt.timedelta(days=58)).isoformat())
    for interval, start in (("1d", d_start), ("5m", m_start)):
        raw = yf.download(syms, start=start, end=end, interval=interval, group_by="ticker",
                          auto_adjust=False, progress=False, prepost=False)
        for s in syms:
            try:
                n = _save(raw[s], s, interval, interval != "1d")
            except KeyError:
                n = 0
            if not n:
                print(f"no {interval} data for {s}", file=sys.stderr)
    print(f"{len(syms)} symbols refreshed in {OUT}")


if __name__ == "__main__":
    from lib import runlog
    with runlog.script("refresh-bars"):
        main()
