"""Load user configuration and compute risk-checked position sizes.

All position sizing flows through `position_size()` so the risk % and the
max-position cap are enforced in exactly one place.
"""
import datetime
import json
import math
import os

import yaml

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EQUITY_CACHE = os.path.join(_ROOT, "output", "account_equity.json")


def load_risk(path=None):
    path = path or os.path.join(_ROOT, "config", "risk.yaml")
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_strategy(path=None):
    path = path or os.path.join(_ROOT, "config", "strategy.yaml")
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_watchlist(path=None):
    path = path or os.path.join(_ROOT, "config", "watchlist.txt")
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(line.upper())
    return out


def add_to_watchlist(symbols, path=None):
    """Append any symbols not already in the watchlist file. Returns those added.

    Used to auto-add currently-held tickers so research/exit routines cover them.
    """
    path = path or os.path.join(_ROOT, "config", "watchlist.txt")
    existing = set(load_watchlist(path))
    to_add = [s.upper() for s in symbols if s.upper() not in existing]
    if to_add:
        # Ensure the file ends with a newline before appending, so a missing
        # trailing newline can't concatenate the last line with the first add.
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        prefix = "" if (content == "" or content.endswith("\n")) else "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(prefix + "\n".join(to_add) + "\n")
    return to_add


def catastrophic_stop(entry, side="long", risk=None, atr=None):
    """Hard max-loss stop price — the floor that is ALWAYS honored, even under
    no_exit_at_loss. Distance from entry = the wider of
    `limits.catastrophic_stop_pct` and `limits.catastrophic_stop_atr_mult` ×
    `atr` (daily ATR(14), in price units) when `atr` is given.
    Use `stop_plan()` to also learn whether the trade is too wide to take."""
    return stop_plan(entry, atr=atr, side=side, risk=risk)["stop"]


def stop_plan(entry, atr=None, side="long", risk=None):
    """The catastrophic stop for a new entry, with the reason and a go/no-go.

    `atr` = daily ATR(14) in price units (`lib.indicators.atr` on daily bars,
    or the `atr` column of `add_indicators`). Returns
      {stop, pct, basis: 'pct'|'atr', atr_pct, ok, reason}
    `ok` is False when the stop would sit further than
    `limits.catastrophic_stop_max_pct` from entry: skip that trade (sizing off
    such a stop leaves a position too small to matter, and the name is too
    volatile for this book)."""
    risk = risk or load_risk()
    lim = risk["limits"]
    base = float(lim["catastrophic_stop_pct"])
    mult = float(lim.get("catastrophic_stop_atr_mult", 0) or 0)
    cap = float(lim.get("catastrophic_stop_max_pct", 100) or 100)
    entry = float(entry)
    atr_pct = (float(atr) / entry * 100.0) if atr and entry else None
    pct, basis = base, "pct"
    if atr_pct is not None and mult > 0 and mult * atr_pct > base:
        pct, basis = mult * atr_pct, "atr"
    ok = pct <= cap
    stop = entry * (1 - pct / 100.0) if side == "long" else entry * (1 + pct / 100.0)
    if basis == "atr":
        reason = (f"stop {pct:.1f}% = {mult:g} × daily ATR ({atr_pct:.1f}%), "
                  f"wider than the {base:g}% minimum")
    else:
        reason = f"stop {pct:.1f}% (the {base:g}% minimum covers {mult:g} × ATR)"
    if not ok:
        reason += f"; over the {cap:g}% maximum: skip this trade"
    return {"stop": round(stop, 2), "pct": round(pct, 2), "basis": basis,
            "atr_pct": round(atr_pct, 2) if atr_pct is not None else None,
            "ok": ok, "reason": reason}


def save_account_equity(value_usd, account=None, path=None):
    """Record the account's NetLiquidation (USD) from IBKR for sizing.
    `lib.ibkr.connect()` calls this, so any later sizing — in this process or
    another one — uses the real account value while it is fresh."""
    path = path or EQUITY_CACHE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"net_liquidation_usd": float(value_usd), "account": account,
                   "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}, f)


def account_size(risk=None, path=None):
    """Sizing base in USD and where it came from: `(value, source)`.

    The account's NetLiquidation from IBKR (cached by `connect()`) when it is
    younger than `account.equity_max_age_hours`; otherwise `account.size_usd`
    (no broker, e.g. cloud runs). source is 'ibkr' or 'config'."""
    risk = risk or load_risk()
    acct = risk["account"]
    max_age = float(acct.get("equity_max_age_hours", 24))
    try:
        with open(path or EQUITY_CACHE, encoding="utf-8") as f:
            c = json.load(f)
        at = datetime.datetime.fromisoformat(c["fetched_at"])
        age_h = (datetime.datetime.now(datetime.timezone.utc) - at).total_seconds() / 3600
        value = float(c["net_liquidation_usd"])
        if value > 0 and age_h <= max_age:
            return value, "ibkr"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return float(acct["size_usd"]), "config"


def position_size(entry, stop, style="swing", risk=None):
    """Return integer share count for a trade, risk-checked and capped.

    shares = min(risk_budget / |entry-stop|, capital_cap / entry), floored.

    All limits are PERCENTAGES of the account (no hardcoded $ amounts): the
    IBKR net liquidation value when known, else `account.size_usd` — see
    `account_size()`.
      - risk_budget = account × `<style>.risk_per_trade_pct`%  (max loss if stop hits)
      - capital_cap = account × `<style>.max_position_pct`% if set, else the global
        `limits.max_position_pct`%.
    So a tight stop hits the capital cap (deploys near max_position_pct); a wide
    stop trims the position to hold the risk cap. Day trades carry their own
    own caps (`day_trading.*` in risk.yaml); swings use their risk % + the global cap.

    IMPORTANT: pass the stop that will actually be HONORED. With no_exit_at_loss
    on, the only enforced downside stop is the catastrophic floor, so size off
    `catastrophic_stop(entry, atr=daily_atr)` — otherwise risk-per-trade is
    understated. A wider (ATR) stop gives fewer shares for the same $ risk.
    """
    risk = risk or load_risk()
    account, _ = account_size(risk)
    style_key = "day_trading" if style.startswith("day") else "swing_trading"
    cfg = risk.get(style_key, {})

    per_share_risk = abs(float(entry) - float(stop))
    if per_share_risk <= 0:
        raise ValueError("entry and stop must differ")

    risk_budget = account * float(cfg.get("risk_per_trade_pct", 0.5)) / 100.0
    cap_pct = float(cfg.get("max_position_pct", risk["limits"]["max_position_pct"]))
    cap_value = account * cap_pct / 100.0

    raw = risk_budget / per_share_risk
    cap_shares = cap_value / float(entry)
    return max(0, math.floor(min(raw, cap_shares)))
