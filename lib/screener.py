"""Yahoo Finance candidate discovery + data fallback (free, no subscription).

Use for SCREENING (finding candidates beyond the watchlist) and as a HISTORICAL
DATA fallback when the IBKR scanner times out or you're offline from Gateway.
IBKR remains the source of truth for positions, orders, and execution.

Quotes are delayed — fine for swing/screening, not for real-time day-trade fills.
Returns bars with the same lowercase columns as lib.data (date/open/high/low/
close/volume) so lib.indicators works unchanged.
"""
import sys
import warnings

import yfinance as yf

from lib import yahoo

try:                                    # custom full-market screener (yfinance >= 0.2.4x)
    from yfinance import EquityQuery as _Q
except Exception:                       # pragma: no cover - very old yfinance
    _Q = None

warnings.filterwarnings("ignore")


def _warn(msg):
    """Visible warning to stderr (warnings module is filtered to ignore above)."""
    print(f"[screener] WARN: {msg}", file=sys.stderr)

# Yahoo predefined screens most relevant to day/swing discovery.
SCREENS = {
    "gainers": "day_gainers",
    "losers": "day_losers",
    "most_active": "most_actives",
    "small_cap_gainers": "small_cap_gainers",
    "aggressive_small_caps": "aggressive_small_caps",
    "growth_tech": "growth_technology_stocks",
    "most_shorted": "most_shorted_stocks",
}


def yahoo_screen(name="gainers", count=25):
    """Return a list of ticker symbols from a Yahoo predefined screen.

    `name` is one of SCREENS keys (or a raw Yahoo screen id). Skips gracefully
    (returns []) if Yahoo is unreachable or the screen id is unknown — but emits
    a stderr warning on FAILURE so a silent degradation to watchlist-only is
    visible in the run log (a genuine empty screen warns nothing).
    """
    key = SCREENS.get(name, name)
    try:
        res = yahoo.retry(yf.screen, key, count=count, label=f"screen '{name}'")
        return [q["symbol"] for q in res.get("quotes", []) if q.get("symbol")]
    except Exception as e:
        _warn(f"screen '{name}' failed ({type(e).__name__}: {e}) — skipped")
        return []


def discover(names=("gainers", "most_active"), per=25, market_scan_kwargs=None):
    """Union of the custom market scan + several predefined screens -> de-duped symbols.

    Discovery order (preserves first-seen): the **custom relative-volume market scan**
    (`market_scan`, TradingView-style — the broad net) FIRST, then the predefined Yahoo
    screens in `names`. Pass `market_scan_kwargs={}` to use the defaults, or a dict to
    tune thresholds (e.g. premarket: `{"min_relvol": 0}` since relvol under-reports
    before the session). Pass `market_scan_kwargs=None` (default) to RUN it with
    defaults; pass `False` to skip it (predefined screens only).

    Emits a stderr warning if EVERY source came back empty — discovery has degraded to
    watchlist + holdings only, which the caller must surface in the report rather than
    imply the whole market was scanned.
    """
    seen, out = set(), []

    if market_scan_kwargs is not False:
        for s in market_scan_symbols(**(market_scan_kwargs or {})):
            if s not in seen:
                seen.add(s)
                out.append(s)

    for n in names:
        for s in yahoo_screen(n, per):
            if s not in seen:
                seen.add(s)
                out.append(s)
    if not out:
        _warn(f"market_scan + screens {tuple(names)} returned 0 symbols — discovery "
              f"DEGRADED to holdings only; say so in the report")
    return out


def dynamic_universe(names=("gainers", "most_active", "growth_tech"), per=25,
                     min_relvol=0, include_movers=True, top_movers=12,
                     extra=None):
    """The fully-dynamic candidate universe — NO static watchlist.

    Searches the live market every call and unions every source already wired up:
      1. the full-market relative-volume scan (`market_scan`, TradingView-style),
      2. the Yahoo Finance discovery screens (`names`),
      3. the near-real-time pre-market/intraday movers (`realtime.premarket_movers`).
    Returns a deduped, order-preserving symbol list. Pass `extra` (e.g. current
    holdings) to fold in names that must always be covered. `min_relvol=0` suits
    pre-open (cumulative relvol under-reports before 9:30); raise it intraday.

    Replaces `config.load_watchlist()` as the universe source — the watchlist file
    is now only an optional user pin list (empty by default).
    """
    out, seen = [], set()

    def _add(sym):
        u = str(sym).upper().strip()
        if u and u not in seen:
            seen.add(u); out.append(u)

    try:
        for s in discover(names, per=per, market_scan_kwargs={"min_relvol": min_relvol}):
            _add(s)
    except Exception as e:
        _warn(f"discover() failed in dynamic_universe: {e}")

    if include_movers:
        try:
            from lib.realtime import premarket_movers
            for m in premarket_movers(top_n=top_movers):
                _add(m.get("sym") if isinstance(m, dict) else m)
        except Exception as e:
            _warn(f"premarket_movers() failed in dynamic_universe: {e}")

    for s in (extra or []):
        _add(s)

    if not out:
        _warn("dynamic_universe returned 0 symbols — market data feed likely down; "
              "fall back to holdings only and say so in the report")
    return out


def market_scan(min_price=5, min_mktcap=2_000_000_000, min_dayvol=1_000_000,
                min_pct_change=3.0, min_relvol=2.0, region="us", size=50):
    """Full-market relative-volume screen (TradingView-style) via a custom Yahoo query.

    Replicates the user's TradingView swing filter (Price > $5, Mkt cap > $2B,
    Vol > 1M, Rel vol > 2, sorted by % change). Unlike `yahoo_screen`, which only
    pulls Yahoo's CANNED screens, this builds a custom `EquityQuery` so we can set
    our own thresholds and scan the WHOLE market, not just a fixed list.

    Server-side filters (Yahoo-side): region, intradayprice, intradaymarketcap,
    dayvolume, percentchange. Yahoo CANNOT filter on a ratio, so **relative volume
    is computed client-side** (`volume / averageDailyVolume3Month`) and the
    `min_relvol` cut is applied here after fetch.

    Returns a list of dicts, sorted by relvol desc:
        {symbol, price, pct_change, volume, avg_vol_3m, relvol, mktcap}

    NOTE on relvol timing: `volume` is the CUMULATIVE session volume so far vs the
    3-month daily average, so **pre-market it under-reports** (little has traded yet).
    Pre-market: pass `min_relvol=0` and lean on `pct_change` / gap; relvol is most
    meaningful once the regular session is underway. Returns [] (with a stderr warn)
    if the custom-query API is unavailable or Yahoo is unreachable. When Yahoo
    refuses (401/429) after retries, falls back to `lib.yahoo.tradingview_scan`
    (rows carry `source`: 'yahoo' | 'tradingview').
    """
    if _Q is None:
        _warn("EquityQuery unavailable (old yfinance) - market_scan skipped; "
              "falling back to predefined screens only")
        return []
    try:
        q = _Q("and", [
            _Q("eq", ["region", region]),
            _Q("gt", ["intradayprice", min_price]),
            _Q("gt", ["intradaymarketcap", min_mktcap]),
            _Q("gt", ["dayvolume", min_dayvol]),
            _Q("gt", ["percentchange", min_pct_change]),
        ])
        res = yahoo.retry(yf.screen, q, sortField="percentchange", sortAsc=False,
                          size=size, label="market_scan")
    except Exception as e:
        _warn(f"market_scan query failed ({type(e).__name__}: {e}) - trying TradingView")
        rows = yahoo.tradingview_scan(min_price=min_price, min_mktcap=min_mktcap,
                                      min_dayvol=min_dayvol, min_pct_change=min_pct_change,
                                      min_relvol=min_relvol, size=size)
        if rows:
            yahoo.note_problem("market_scan: Yahoo refused, used the TradingView scanner")
        return rows

    rows = []
    for x in res.get("quotes", []):
        sym = x.get("symbol")
        if not sym:
            continue
        vol = x.get("regularMarketVolume") or 0
        avg = x.get("averageDailyVolume3Month") or 0
        relvol = (vol / avg) if avg else None
        if min_relvol > 0 and (relvol is None or relvol < min_relvol):
            continue
        rows.append({
            "symbol": sym,
            "price": x.get("regularMarketPrice"),
            "pct_change": x.get("regularMarketChangePercent"),
            "volume": vol,
            "avg_vol_3m": avg,
            "relvol": round(relvol, 2) if relvol is not None else None,
            "mktcap": x.get("marketCap"),
            "source": "yahoo",
        })
    rows.sort(key=lambda r: (r["relvol"] is None, -(r["relvol"] or 0)))
    return rows


def market_scan_symbols(**kwargs):
    """`market_scan` reduced to just the ticker list (for feeding into discover/scan)."""
    return [r["symbol"] for r in market_scan(**kwargs)]


def oversold_reversion(extra=None, per=40, knife_gate_200=True, want=("BUYABLE_DIP",),
                       include_wait=False, tape_score=None):
    """Discover beaten-down names that are turning back up — the mean-reversion
    board. Complements discover()/dynamic_universe(), which only look
    at gainers/most-active (momentum). This looks at the LOSERS.

    Pulls Yahoo's `day_losers` + `most_shorted` screens (the names that DROPPED),
    unions `extra` (e.g. current holdings — our own underwater names are prime
    reversion candidates), runs each through indicators.reversion_quality on daily
    bars, and returns the ones that are BUYABLE_DIP (dropped hard, still quality,
    and the turn has started). Set `include_wait=True` to also return OVERSOLD_WAIT
    names (dropped & oversold but no reclaim yet — a watchlist).

    Rules from `dip:` in config/strategy.yaml:
      - `require_close_above_prior_high`: BUYABLE_DIP needs a close above the
        prior day's high (else OVERSOLD_WAIT with `trigger` = that high).
      - weak tape: pass `tape_score` (lib.realtime.day_trade_conditions score).
        Below `weak_tape_score`, a name under `min_price_weak_tape` that is
        also below its 200 SMA is relabelled WEAK_TAPE_SKIP (not buyable).
      - `max_per_day` is applied by the caller (recommend the top N only).

    Returns a list of dicts: {sym, last, label, off_high_pct, below20_atr, rsi,
    above_200, ideal_entry, target, stop, rr, trigger, confirmed, atr, reason},
    sorted best-first (buyable first, then by R:R). `atr` is the daily ATR(14)
    for `lib.config.stop_plan`. Degrades gracefully (skips unreadable names).
    """
    from lib.config import load_strategy
    from lib.indicators import add_indicators, reversion_quality
    dcfg = (load_strategy() or {}).get("dip", {}) or {}
    confirm = bool(dcfg.get("require_close_above_prior_high", False))
    weak = (tape_score is not None
            and float(tape_score) < float(dcfg.get("weak_tape_score", 5)))
    min_px = float(dcfg.get("min_price_weak_tape", 10))
    want = set(want) | ({"OVERSOLD_WAIT"} if include_wait else set())
    cand, seen = [], set()
    for s in (list(yahoo_screen("losers", per)) + list(yahoo_screen("most_shorted", per))
              + [str(x).upper() for x in (extra or [])]):
        u = str(s).upper().strip()
        if u and u not in seen:
            seen.add(u); cand.append(u)
    out = []
    for sym in cand:
        try:
            df = yahoo_bars(sym, "1y", "1d")
            if df is None or len(df) < 210:
                continue
            df = add_indicators(df)
            rq = reversion_quality(df, knife_gate_200=knife_gate_200,
                                   require_confirm=confirm)
            last = round(float(df["close"].iloc[-1]), 2)
            if weak and rq.get("label") == "BUYABLE_DIP" and last < min_px \
                    and not rq.get("above_200"):
                rq = {**rq, "label": "WEAK_TAPE_SKIP", "buyable_dip": False,
                      "reason": f"weak tape ({tape_score}/10): under ${min_px:g} and "
                                f"below the 200 SMA — skip"}
            if rq.get("label") in want:
                out.append({"sym": sym, "last": last,
                            "atr": round(float(df["atr"].iloc[-1]), 4), **rq})
        except Exception:
            continue
    out.sort(key=lambda r: (r["label"] != "BUYABLE_DIP", -(r.get("rr") or 0)))
    return out


def _repair_daily(symbol, h):
    """Yahoo sometimes serves the latest daily bar with empty prices (Dec 16:
    every symbol's Dec 15 bar was NaN, so every swing check came out NaN).
    Rebuild an empty day from that day's hourly bars; drop it if that fails.
    Either way it is recorded as a data problem."""
    import pandas as pd
    bad = h["Close"].isna()
    if not bad.any():
        return h
    h = h.copy()
    try:
        hourly = yahoo.retry(yf.Ticker(symbol).history, period="1mo", interval="1h",
                             auto_adjust=True, label=f"hourly {symbol}")
    except Exception:
        hourly = None
    fixed = []
    for ts in h.index[bad]:
        day = hourly[hourly.index.date == ts.date()] if hourly is not None and not hourly.empty else None
        if day is not None and not day.empty and day["Close"].notna().any():
            day = day.dropna(subset=["Close"])
            h.loc[ts, ["Open", "High", "Low", "Close", "Volume"]] = [
                float(day["Open"].iloc[0]), float(day["High"].max()), float(day["Low"].min()),
                float(day["Close"].iloc[-1]), float(day["Volume"].sum())]
            fixed.append(str(ts.date()))
    h = h[h["Close"].notna()]
    yahoo.note_problem(f"daily bars: empty Yahoo bar for {symbol} "
                       + (f"rebuilt from hourly ({', '.join(fixed)})" if fixed else "dropped"))
    return h if isinstance(h, pd.DataFrame) else None


def yahoo_bars(symbol, period="1y", interval="1d"):
    """Historical OHLCV from Yahoo as a DataFrame matching lib.data's format.

    Columns: date, open, high, low, close, volume (lowercase). period/interval
    use yfinance conventions (e.g. period='1y'/'5d', interval='1d'/'5m').
    Returns None if no data.
    """
    h = yahoo.retry(yf.Ticker(symbol).history, period=period, interval=interval,
                    auto_adjust=True, label=f"bars {symbol}")
    if h is None or h.empty:
        return None
    if interval == "1d":
        h = _repair_daily(symbol, h)
        if h is None or h.empty:
            return None
    h = h.reset_index()
    h.columns = [str(c).lower() for c in h.columns]
    if "datetime" in h.columns:        # intraday index is 'Datetime'
        h = h.rename(columns={"datetime": "date"})
    keep = [c for c in ("date", "open", "high", "low", "close", "volume") if c in h.columns]
    return h[keep]
