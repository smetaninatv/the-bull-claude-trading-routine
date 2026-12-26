"""Data-source health check (network). Used by the nightly cloud task.

  python -m lib.health          # prints JSON; exit 1 when something is degraded
Checks each source the routines depend on and reports what failed, in plain
words, so the email can say exactly what's wrong before the pre-market run.
"""
import json
import sys
import time


def _market_strength(realtime):
    """VIX from the tape score. On a US market holiday day_trade_conditions()
    short-circuits with vix=None by design, which is not a data failure: report
    the closed market instead, so the nightly check doesn't flag DEGRADED."""
    c = realtime.day_trade_conditions()
    if c.get("vix") is None and c.get("session") == "holiday":
        return c.get("verdict") or "market holiday"
    return c.get("vix")


def check():
    from lib import realtime, screener, yahoo
    results, problems = [], []

    def probe(name, fn, ok):
        t = time.time()
        try:
            v = fn(); good = ok(v)
        except Exception as e:
            v, good = f"{type(e).__name__}: {e}", False
        results.append({"check": name, "ok": bool(good), "value": v if isinstance(v, (int, float, str, list, dict)) else str(v),
                        "seconds": round(time.time() - t, 1)})
        if not good:
            problems.append(f"{name}: {v}")

    probe("Yahoo canned screen (gainers)", lambda: len(screener.yahoo_screen("gainers", 25)), lambda n: n > 0)
    probe("Yahoo market scan (needs the crumb)",
          lambda: sorted({r.get("source") for r in screener.market_scan(min_relvol=0, size=25)}),
          lambda s: s == ["yahoo"])
    probe("TradingView scanner", lambda: len(yahoo.tradingview_scan(min_relvol=0, size=25)), lambda n: n > 0)
    probe("Yahoo daily bars (SPY 1y)", lambda: len(screener.yahoo_bars("SPY", "1y", "1d")), lambda n: n > 200)
    probe("VIX + market strength score", lambda: _market_strength(realtime), lambda v: v is not None)
    probe("Yahoo crumb usable", yahoo.crumb_ok, bool)
    problems += [p for p in yahoo.problems() if p not in problems]
    return {"ok": not problems, "problems": problems, "checks": results}


if __name__ == "__main__":
    sys.path.insert(0, ".")
    from lib import runlog
    with runlog.script("health") as log:
        r = check()
        print(json.dumps(r, indent=1, default=str))
        log.result = "healthy" if r["ok"] else "DEGRADED: " + "; ".join(r["problems"])[:300]
        log.status = "ok" if r["ok"] else "warn"
    sys.exit(0 if r["ok"] else 1)
