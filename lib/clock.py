"""One clock for the desk, so tests and evals can freeze time.

`now_et()` is the current US/Eastern time — or, when the environment variable
`TRADING_NOW` holds an ISO timestamp (e.g. `2026-12-21T09:45-05:00`; a naive
value is read as US/Eastern), that fixed moment. Used by lib.hours, lib.desk,
lib.realtime and lib.daytrade instead of `datetime.now`.
"""
import datetime
import os

import pytz

ET = pytz.timezone("US/Eastern")


def frozen():
    """The frozen time from TRADING_NOW (aware, ET), or None."""
    raw = os.environ.get("TRADING_NOW", "").strip()
    if not raw:
        return None
    t = datetime.datetime.fromisoformat(raw)
    return ET.localize(t) if t.tzinfo is None else t.astimezone(ET)


def now_et():
    """Current time in US/Eastern (frozen when TRADING_NOW is set)."""
    return frozen() or datetime.datetime.now(ET)


def today_et():
    return now_et().date()
