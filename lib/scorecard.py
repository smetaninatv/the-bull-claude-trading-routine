"""Suggestion scorecard: would the desk's suggestions have worked?

Replays each emailed suggestion (limit buy + stop + target) against real
5-minute bars from the moment the email went out, then scores it in R
(1R = the risk the trade was sized for). Used by the `suggestion-review`
skill every week.

Input: a JSON list of picks, one per suggestion:
  {"date": "2026-12-21", "sym": "VIA", "kind": "swing"|"dip"|"day",
   "limit": 40.71, "stop": 37.45, "target": 48.33,
   "src": "market-open"|"premarket"|"ad-hoc",
   "time_et": "09:45",            # optional; default by src
   "day_stop": 103.58,            # day trades: intraday exit level (optional)
   "tape": 6}                     # day's tape score from the email (optional)

Replay rules (state them in the report):
- A limit buy rests `orders.stale_entry_sessions` sessions (day trades: that
  day only) starting at the email time; it fills when a bar's low <= limit,
  at min(bar open, limit).
- After the fill: stop if low <= stop (the fill bar counts: pessimistic);
  target if high >= target from the next bar; same bar both -> stop.
- Day trades exit at the day stop, the target, or the close.
- Still open at the end -> marked at the last price.
Regular-hours bars only (extended-hours fills are not modelled).

CLI:  python -m lib.scorecard picks.json [--md out.md] [--csv out.csv]
"""
import argparse
import datetime as dt
import json
import sys
import warnings

import pandas as pd
import pytz

warnings.filterwarnings("ignore")
ET = pytz.timezone("US/Eastern")
DEFAULT_TIME = {"market-open": "09:45", "premarket": "09:30", "ad-hoc": "12:00"}


def _valid_sessions():
    from lib.config import load_strategy
    return int(((load_strategy() or {}).get("orders", {}) or {}).get("stale_entry_sessions", 3))


def dedupe(picks):
    """One row per (date, sym): the market-open version wins over premarket
    (it is the final call); a premarket pick that market-open dropped stays,
    tagged src='premarket' (assumed placed at the open)."""
    best = {}
    for p in picks:
        k = (p["date"], p["sym"].upper())
        if k not in best or p.get("src") == "market-open":
            best[k] = {**p, "sym": p["sym"].upper()}
    return sorted(best.values(), key=lambda p: (p["date"], p["sym"]))


def _bars(syms, start, end, interval):
    import yfinance as yf
    from lib import yahoo
    raw = yahoo.retry(yf.download, sorted(set(syms)), start=start, end=end,
                      interval=interval, group_by="ticker", auto_adjust=False,
                      progress=False, threads=True, prepost=False,
                      label=f"scorecard {interval} bars")
    if raw.empty:
        return raw
    if raw.index.tz is None:
        # daily bars are calendar dates (and fixture bars are ET wall-clock):
        # read them as ET. Labelling them UTC would shift each day back to
        # 19:00 the evening before and leak that day's bar into "prior" data.
        raw.index = raw.index.tz_localize(ET)
    raw.index = raw.index.tz_convert(ET)
    return raw


def _sym_df(raw, sym):
    try:
        df = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
    except KeyError:
        return None
    return df.dropna(how="all")


def _sim(df, lim, stop, tgt, kind, valid, day_stop=None):
    """Return dict(result, fill, fill_day, exit, R, best%, worst%) or None if no fill."""
    days = sorted({i.date() for i in df.index})
    keep = set(days[:1] if kind == "day" else days[:valid])
    win = df[[i.date() in keep for i in df.index]]
    hit = win[win["Low"] <= lim]
    if hit.empty:
        return None
    ft = hit.index[0]
    fill = min(float(df.loc[ft, "Open"]), lim)
    post = df[df.index >= ft]
    if kind == "day":
        post = post[[i.date() == ft.date() for i in post.index]]
    sl = day_stop if (kind == "day" and day_stop) else stop
    ex = res = None
    for k, (_, b) in enumerate(post.iterrows()):
        if b["Low"] <= sl:
            ex, res = (min(float(b["Open"]), sl) if k else sl), "STOP"
            break
        if k and b["High"] >= tgt:
            ex, res = max(float(b["Open"]), tgt), "TARGET"
            break
    if ex is None:
        ex = float(post["Close"].iloc[-1])
        res = "CLOSE (day)" if kind == "day" else "OPEN"
    risk = fill - sl
    return {"result": res, "fill": round(fill, 2), "fill_day": str(ft.date()),
            "exit": round(ex, 2), "pnl%": round((ex / fill - 1) * 100, 1),
            "R": round((ex - fill) / risk, 2) if risk > 0 else None,
            "best%": round((float(post["High"].max()) / fill - 1) * 100, 1),
            "worst%": round((float(post["Low"].min()) / fill - 1) * 100, 1)}


def replay(picks, valid=None, end=None):
    """Replay picks on 5-min bars (falls back to daily bars for dates older
    than Yahoo's ~60-day 5-min window). Returns a DataFrame, one row per pick."""
    picks = dedupe(picks)
    if not picks:
        return pd.DataFrame()
    valid = valid or _valid_sessions()
    start = min(p["date"] for p in picks)
    end = end or (dt.date.today() + dt.timedelta(days=1)).isoformat()
    syms = [p["sym"] for p in picks]
    try:
        m5 = _bars(syms, start, end, "5m")
    except Exception:
        m5 = None
    rows = []
    for p in picks:
        df = _sym_df(m5, p["sym"]) if m5 is not None else None
        t = p.get("time_et") or DEFAULT_TIME.get(p.get("src"), "09:45")
        t0 = ET.localize(dt.datetime.fromisoformat(f"{p['date']} {t}"))
        row = {k: p.get(k) for k in ("date", "sym", "kind", "src", "limit", "stop", "target", "tape")}
        if df is None or df.empty or df[df.index >= t0].empty:
            row.update(result="NO DATA"); rows.append(row); continue
        df = df[df.index >= t0]
        row["px_at_email"] = round(float(df["Open"].iloc[0]), 2)
        row["last"] = round(float(df["Close"].iloc[-1]), 2)
        row["dist%"] = round((p["limit"] / row["px_at_email"] - 1) * 100, 1)
        r = _sim(df, float(p["limit"]), float(p["stop"]), float(p["target"]),
                 p.get("kind", "swing"), valid, p.get("day_stop"))
        if r is None:
            hi = float(df["High"].max())
            row.update(result="NO FILL", ran_above_limit_pct=round((hi / p["limit"] - 1) * 100, 1))
        else:
            row.update(r)
            if r["result"] == "STOP":
                row["now_vs_fill%"] = round((row["last"] / r["fill"] - 1) * 100, 1)
        rows.append(row)
    return pd.DataFrame(rows)


def _context(picks, end=None):
    """Per pick: (pick, daily ATR as of the prior close, below-200-SMA flag, 5-min bars from email time)."""
    from lib.indicators import add_indicators
    start = min(p["date"] for p in picks)
    end = end or (dt.date.today() + dt.timedelta(days=1)).isoformat()
    first = (dt.date.fromisoformat(start) - dt.timedelta(days=400)).isoformat()
    daily = _bars([p["sym"] for p in picks], first, end, "1d")
    m5 = _bars([p["sym"] for p in picks], start, end, "5m")
    ctx = []
    for p in picks:
        d = _sym_df(daily, p["sym"]); f = _sym_df(m5, p["sym"])
        if d is None or f is None or d.empty or f.empty:
            continue
        d = add_indicators(d.rename(columns=str.lower))
        prior = d[d.index.date < dt.date.fromisoformat(p["date"])]
        if prior.empty:
            continue
        t = p.get("time_et") or DEFAULT_TIME.get(p.get("src"), "09:45")
        t0 = ET.localize(dt.datetime.fromisoformat(f"{p['date']} {t}"))
        ctx.append((p, float(prior["atr"].iloc[-1]),
                    float(prior["close"].iloc[-1]) < float(prior["sma200"].iloc[-1]),
                    f[f.index >= t0]))
    return ctx


def _score(ctx, mult, cap, weak, valid, base, wt, minpx):
    """Score each pick under one rule set. Returns a list of row dicts."""
    rows = []
    for p, atr, below200, f in ctx:
        kind = p.get("kind", "swing")
        row = {"date": p["date"], "sym": p["sym"], "kind": kind, "src": p.get("src")}
        if weak and kind == "dip" and p.get("tape") is not None \
                and p["tape"] < wt and p["limit"] < minpx and below200:
            rows.append({**row, "result": "SKIP (weak tape)"}); continue
        pct = max(base, mult * atr / p["limit"] * 100) if mult else base
        if kind != "day" and pct > cap:
            rows.append({**row, "result": f"SKIP (stop {pct:.1f}% > {cap:g}%)"}); continue
        stop = p["stop"] if kind == "day" else p["limit"] * (1 - pct / 100)
        r = _sim(f, p["limit"], stop, p["target"], kind, valid, p.get("day_stop"))
        rows.append({**row, "stop_pct": round(pct, 2), **(r or {"result": "NO FILL"})})
    return rows


def _rule_params():
    from lib.config import load_risk, load_strategy
    lim = load_risk()["limits"]
    dcfg = (load_strategy() or {}).get("dip", {}) or {}
    return dict(base=float(lim["catastrophic_stop_pct"]),
                mult=float(lim.get("catastrophic_stop_atr_mult", 0) or 0) or None,
                cap=float(lim.get("catastrophic_stop_max_pct", 100) or 100),
                wt=float(dcfg.get("weak_tape_score", 5)),
                minpx=float(dcfg.get("min_price_weak_tape", 10)))


def current_rules(picks, valid=None, end=None, ctx=None):
    """Score the picks under the rules in config/ right now (ATR stop, cap,
    weak-tape dip filter). DataFrame, one row per pick. This is what CI
    compares between a PR and main."""
    picks = dedupe(picks)
    rp = _rule_params()
    ctx = ctx if ctx is not None else _context(picks, end)
    return pd.DataFrame(_score(ctx, rp["mult"], rp["cap"], True, valid or _valid_sessions(),
                               rp["base"], rp["wt"], rp["minpx"]))


def whatif(picks, mults=(None, 1.0, 1.5, 2.0), caps=(15, 20, 25), weak_tape=(False, True),
           valid=None, end=None, ctx=None):
    """Re-score the same picks under alternative stop / dip rules.

    mult=None = flat `limits.catastrophic_stop_pct`. Otherwise the stop is the
    wider of that and mult × daily ATR(14) (as of the prior close); a pick
    whose stop exceeds `cap`% is skipped. weak_tape=True applies the dip
    weak-tape filter (`dip.*` in strategy.yaml) using each pick's `tape`.
    Returns a DataFrame sorted by total R (best first); the row matching the
    current config is flagged `current=True`."""
    picks = dedupe(picks)
    rp = _rule_params()
    valid = valid or _valid_sessions()
    ctx = ctx if ctx is not None else _context(picks, end)
    out = []
    for mult in mults:
        for cap in (caps if mult else (100,)):
            for weak in weak_tape:
                rows = [r for r in _score(ctx, mult, cap, weak, valid, rp["base"], rp["wt"], rp["minpx"])
                        if r.get("R") is not None]
                out.append({"atr_mult": mult, "cap%": cap if mult else None, "weak_tape_filter": weak,
                            "fills": len(rows), "total_R": round(sum(r["R"] for r in rows), 2),
                            "stops": sum(r["result"] == "STOP" for r in rows),
                            "wins": sum(r["R"] > 0 for r in rows),
                            "current": (mult == rp["mult"] and (not mult or cap == rp["cap"]) and weak)})
    return pd.DataFrame(out).sort_values("total_R", ascending=False).reset_index(drop=True)


def summarize(df):
    """Headline numbers for the report (dict)."""
    if df.empty:
        return {"suggestions": 0}
    f = df[df["result"].isin(["STOP", "TARGET", "OPEN", "CLOSE (day)"])]
    nf = df[df["result"] == "NO FILL"]
    st = f[f["result"] == "STOP"]
    by = lambda col: f.groupby(col)["R"].agg(["size", "sum"]).round(2).rename(
        columns={"size": "n", "sum": "R"}).to_dict("index") if not f.empty else {}
    return {
        "suggestions": int(len(df)), "filled": int(len(f)), "no_fill": int(len(nf)),
        "total_R": round(float(f["R"].sum()), 2) if not f.empty else 0.0,
        "targets": int((f["result"] == "TARGET").sum()), "stops": int(len(st)),
        "open": int((f["result"] == "OPEN").sum()),
        "by_kind": by("kind"), "by_src": by("src"),
        "stopped_then_recovered": st[st.get("now_vs_fill%", pd.Series(dtype=float)) > 0]["sym"].tolist()
        if "now_vs_fill%" in st else [],
        "unfilled_ran_10pct": nf[nf["ran_above_limit_pct"] >= 10]["sym"].tolist()
        if "ran_above_limit_pct" in nf else [],
        "median_unfilled_run%": float(nf["ran_above_limit_pct"].median()) if len(nf) else None,
    }


def _md_table(df):
    """Plain markdown table (no tabulate dependency)."""
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        out.append("| " + " | ".join("" if pd.isna(v) else str(v) for v in r.tolist()) + " |")
    return "\n".join(out)


def to_markdown(df, s, wi=None):
    lines = [f"**{s.get('suggestions', 0)} suggestions · {s.get('filled', 0)} would have filled · "
             f"total {s.get('total_R', 0):+.2f}R** "
             f"({s.get('targets', 0)} targets, {s.get('stops', 0)} stops, {s.get('open', 0)} still open, "
             f"{s.get('no_fill', 0)} never filled)", ""]
    cols = [c for c in ("date", "sym", "kind", "src", "limit", "px_at_email", "result", "fill",
                        "exit", "pnl%", "R", "best%", "worst%", "now_vs_fill%",
                        "ran_above_limit_pct") if c in df.columns]
    if not df.empty:
        lines.append(_md_table(df[cols]))
    if wi is not None and not wi.empty:
        lines += ["", "**What-if (same picks, other rules):**", "", _md_table(wi.head(8))]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("picks"); ap.add_argument("--md"); ap.add_argument("--csv")
    ap.add_argument("--no-whatif", action="store_true")
    a = ap.parse_args(argv)
    picks = json.load(open(a.picks, encoding="utf-8"))
    df = replay(picks); s = summarize(df)
    wi = None if a.no_whatif else whatif(picks)
    md = to_markdown(df, s, wi)
    print(md); print("\nSUMMARY_JSON " + json.dumps(s, default=str))
    if a.md:
        open(a.md, "w", encoding="utf-8").write(md + "\n")
    if a.csv:
        df.to_csv(a.csv, index=False)


if __name__ == "__main__":
    sys.path.insert(0, ".")
    from lib import runlog
    with runlog.script("scorecard", sys.argv[1:]):
        main()
