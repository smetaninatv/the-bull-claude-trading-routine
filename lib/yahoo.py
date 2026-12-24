"""Yahoo Finance reliability layer (rate limits, the crumb bug, a TradingView fallback).

Why this exists: in cloud runs Yahoo rate-limits the datacenter IP. When the
first `getcrumb` call gets HTTP 429, yfinance 1.8 stores the error text
("Too Many Requests") AS the crumb, so every later crumb-protected request in
the process (custom `EquityQuery` screens, quote summaries) fails with 401 for
the rest of the run. `heal()` detects that bogus crumb, clears it and fetches a
fresh one with backoff; `retry()` wraps a Yahoo call so a 401/429 triggers a
heal and another attempt.

`tradingview_scan()` is an independent fallback for the relative-volume market
scan (TradingView's public scanner endpoint: no login, returns relative volume
directly).

`problems()` lists what degraded during this process, so a report can say so
instead of guessing.
"""
import sys
import time

import requests
import yfinance as yf

try:
    from yfinance.data import YfData
except Exception:  # pragma: no cover - layout changed in a future yfinance
    YfData = None
try:
    from yfinance.exceptions import YFRateLimitError
except Exception:  # pragma: no cover
    class YFRateLimitError(Exception):
        pass

BACKOFF_S = (2, 5, 12)          # waits between heal / retry attempts
_PROBLEMS = []                  # human-readable degradations seen this process


def _warn(msg):
    print(f"[yahoo] WARN: {msg}", file=sys.stderr)


def note_problem(msg):
    """Record a degradation (deduped) so reports can list it."""
    if msg not in _PROBLEMS:
        _PROBLEMS.append(msg)
        _warn(msg)
        try:
            from lib import runlog
            runlog.event("data_problem", "warn", msg)
        except Exception:
            pass


def problems():
    """Degradations recorded in this process (empty list = data was healthy)."""
    return list(_PROBLEMS)


def setup():
    """Idempotent: let yfinance retry transient network errors itself. In
    fixture mode (TRADING_DATA=fixture) point yfinance at saved files instead."""
    from lib import fakes
    if fakes.data_is_fixture():
        fakes.install_fixture_data()
        return
    try:
        yf.config.network.retries = max(int(yf.config.network.retries or 0), 2)
    except Exception:
        pass


def _bad_crumb(c):
    return (c is None or not str(c).strip() or "Too Many" in str(c)
            or "<html" in str(c).lower() or len(str(c)) > 64)


def crumb_ok():
    """True when yfinance holds a usable crumb."""
    if YfData is None:
        return True
    return not _bad_crumb(getattr(YfData(), "_crumb", None))


def heal(tries=len(BACKOFF_S)):
    """Clear a bogus crumb and fetch a fresh one, backing off on 429.
    Returns True once a usable crumb is held."""
    if YfData is None:
        return True
    yd = YfData()
    for i in range(tries):
        if not _bad_crumb(getattr(yd, "_crumb", None)):
            return True
        yd._crumb = None
        try:
            yd._get_cookie_and_crumb()
        except YFRateLimitError:
            yd._crumb = None
        except Exception:
            yd._crumb = None
        if not _bad_crumb(getattr(yd, "_crumb", None)):
            return True
        time.sleep(BACKOFF_S[min(i, len(BACKOFF_S) - 1)])
    yd._crumb = None                 # never leave the error text cached
    return False


def _is_auth_or_rate(e):
    s = f"{type(e).__name__} {e}"
    return isinstance(e, YFRateLimitError) or "401" in s or "429" in s \
        or "Unauthorized" in s or "Too Many" in s or "Invalid Crumb" in s


def retry(fn, *args, label="yahoo call", tries=len(BACKOFF_S) + 1, **kwargs):
    """Call fn(*args, **kwargs); on 401/429 heal the crumb, back off, retry.
    Re-raises the last error when every attempt fails."""
    last = None
    for i in range(tries):
        try:
            if i:
                heal(tries=1)
            return fn(*args, **kwargs)
        except Exception as e:
            if not _is_auth_or_rate(e):
                raise
            last = e
            if i < tries - 1:
                time.sleep(BACKOFF_S[min(i, len(BACKOFF_S) - 1)])
    note_problem(f"{label}: Yahoo kept refusing ({type(last).__name__}: {last})")
    raise last


TV_URL = "https://scanner.tradingview.com/america/scan"


def tradingview_scan(min_price=5, min_mktcap=2_000_000_000, min_dayvol=1_000_000,
                     min_pct_change=3.0, min_relvol=2.0, size=50, timeout=15):
    """Relative-volume market scan from TradingView's public scanner.

    Same filter and row shape as `lib.screener.market_scan`:
    {symbol, price, pct_change, volume, avg_vol_3m, relvol, mktcap, source}.
    `relvol` = volume / 90-day average volume, the same definition as Yahoo's
    scan (TradingView's own 10-day figure is kept as `relvol_tv`). Returns []
    on failure.
    """
    from lib import fakes
    if fakes.data_is_fixture():
        rows = [dict(r, source="tradingview") for r in fakes.fixture_screen("market_scan")]
        return [r for r in rows if not (min_relvol > 0 and (r.get("relvol") or 0) < min_relvol)]
    body = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "close", "operation": "greater", "right": min_price},
            {"left": "market_cap_basic", "operation": "greater", "right": min_mktcap},
            {"left": "volume", "operation": "greater", "right": min_dayvol},
            {"left": "change", "operation": "greater", "right": min_pct_change},
        ],
        "columns": ["name", "close", "change", "volume", "average_volume_90d_calc",
                    "relative_volume_10d_calc", "market_cap_basic"],
        "sort": {"sortBy": "change", "sortOrder": "desc"},
        "range": [0, int(size)],
    }
    try:
        r = requests.post(TV_URL, json=body, timeout=timeout,
                          headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        data = r.json().get("data", [])
    except Exception as e:
        note_problem(f"TradingView scan failed ({type(e).__name__}: {e})")
        return []
    rows = []
    for x in data:
        name, close, chg, vol, avg, relvol_tv, cap = (x.get("d") or [None] * 7)[:7]
        if not name:
            continue
        # same definition as market_scan (volume / 3-month average), so the
        # min_relvol cut means the same thing whichever source answered
        relvol = (vol / avg) if (vol and avg) else relvol_tv
        if min_relvol > 0 and (relvol is None or relvol < min_relvol):
            continue
        rows.append({"symbol": str(name).replace(".", "-"), "price": close,
                     "pct_change": chg, "volume": vol, "avg_vol_3m": avg,
                     "relvol": round(relvol, 2) if relvol is not None else None,
                     "relvol_tv": round(relvol_tv, 2) if relvol_tv is not None else None,
                     "mktcap": cap, "source": "tradingview"})
    rows.sort(key=lambda r: (r["relvol"] is None, -(r["relvol"] or 0)))
    return rows


setup()
