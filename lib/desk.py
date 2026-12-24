"""Trading-desk dispatcher: which routine is due right now?

Used by the `trading-desk` agent (.claude/agents/trading-desk.md). Pure clock +
run-log logic — no IBKR connection — so it is cheap to call at the start of
every desk run. All times are anchored to US/Eastern (DST-safe via pytz) and
also reported in the user's CET/CEST.

Run log: `output/desk_runs.json` = {routine: [iso_ts, ...]}. The desk records a
routine with `record_run()` after it completes, so a routine isn't repeated the
same day (the laptop isn't always on — we never assume a run happened).
"""
import datetime
import json
import os

import pytz

from lib import hours
from lib.realtime import next_trading_day, rth_close_time
from lib import clock as _clock

ET = pytz.timezone("US/Eastern")
LOCAL = pytz.timezone("Europe/Berlin")  # CET/CEST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS_PATH = os.path.join(_ROOT, "output", "desk_runs.json")

ROUTINES = ("premarket-research", "market-open", "exit-scan",
            "daily-summary", "weekly-review", "housekeeping")
HOUSEKEEPING_EVERY_DAYS = 6             # weekly cleanup (lib.cleanup), after the Sat review

PREMARKET_FROM = datetime.time(7, 0)    # research is useful from ~7:00 ET
# Regular open/close come per day from lib.hours (IBKR's published schedule,
# so early closes are not hardcoded here).
MARKET_OPEN_WINDOW_MIN = 60             # market-open routine valid for first hour


def _load(path=RUNS_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def record_run(routine, now=None, path=RUNS_PATH):
    """Record that `routine` completed at `now` (default: current time)."""
    if routine not in ROUTINES:
        raise ValueError(f"unknown routine {routine!r}; expected one of {ROUTINES}")
    now = now or _clock.now_et()
    runs = _load(path)
    runs.setdefault(routine, []).append(now.astimezone(ET).isoformat())
    runs[routine] = runs[routine][-50:]          # keep the log small
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(runs, f, indent=1)


def last_run(routine, path=RUNS_PATH):
    """Datetime (ET) of the last recorded run of `routine`, or None."""
    ts = _load(path).get(routine)
    return datetime.datetime.fromisoformat(ts[-1]).astimezone(ET) if ts else None


def _ran_since(routine, since, path):
    lr = last_run(routine, path)
    return lr is not None and lr >= since


def _is_trading_day(d):
    return hours.rth_window(d) is not None


def _last_trading_friday_close(now):
    """The most recent Friday regular close (ET) at or before `now`
    (that day's actual close, incl. an early close)."""
    d = now.date()
    while d.weekday() != 4:
        d -= datetime.timedelta(days=1)
    close = ET.localize(datetime.datetime.combine(d, rth_close_time(d)))
    if close > now:
        d -= datetime.timedelta(days=7)
        close = ET.localize(datetime.datetime.combine(d, rth_close_time(d)))
    return close


def desk_status(now=None, path=RUNS_PATH):
    """What should the desk do right now?

    Returns a dict:
      now_et, now_local     — formatted clocks
      session               — lib.hours.session_at(): 'overnight' | 'pre' |
                              'open' | 'post' | 'closed' | 'holiday'
      trading_day           — today is a weekday and not a US holiday
      minutes_since_open, minutes_to_close
      due                   — ordered list of routines to run now (may be empty)
      next                  — human hint for what comes next if nothing is due
      last_runs             — {routine: iso or None}
    """
    now = (now or _clock.now_et()).astimezone(ET)
    today = now.date()
    t = now.time()
    win = hours.rth_window(today)
    trading_day = win is not None
    if win:
        open_dt, close_dt = win
    else:                                          # no session today: nominal times
        cfg = hours._cfg()
        open_dt = ET.localize(datetime.datetime.combine(today, cfg["rth_open"]))
        close_dt = ET.localize(datetime.datetime.combine(today, cfg["rth_close"]))
    CLOSE = close_dt.time()
    midnight = ET.localize(datetime.datetime.combine(today, datetime.time(0, 0)))
    since_open = int((now - open_dt).total_seconds() // 60)
    to_close = int((close_dt - now).total_seconds() // 60)
    session = hours.session_at(now)
    live = session in hours.LIVE_SESSIONS

    ran_today = lambda r: _ran_since(r, midnight, path)  # noqa: E731
    due, nxt = [], None

    if trading_day and PREMARKET_FROM <= t and now < open_dt:
        if not ran_today("premarket-research"):
            due.append("premarket-research")
        else:
            nxt = f"market-open at {open_dt:%H:%M} ET"
            if live:
                due.append("exit-scan")            # market is trading: keep scanning
    elif trading_day and open_dt <= now < close_dt:
        if since_open < MARKET_OPEN_WINDOW_MIN and not ran_today("market-open"):
            due.append("market-open")
        else:
            due.append("exit-scan")            # cadence decided by open positions
    elif trading_day and now >= close_dt:
        if not ran_today("daily-summary"):
            due.append("daily-summary")
        elif live:
            due.append("exit-scan")            # after-hours / overnight session
    elif live:
        due.append("exit-scan")                # overnight / pre-market before research
    if not due and trading_day and t < PREMARKET_FROM:
        nxt = "premarket-research from 7:00 ET"

    # Weekly review: after Friday's close, through the weekend, once per week.
    fri_close = _last_trading_friday_close(now)
    if (now - fri_close) < datetime.timedelta(days=3) and \
            not _ran_since("weekly-review", fri_close, path) and \
            (today.weekday() != 4 or t >= CLOSE):
        if "daily-summary" not in due:          # summary first, then review
            due.append("weekly-review")
        else:
            nxt = "weekly-review after the daily summary"

    # Weekly housekeeping (lib.cleanup): from Saturday afternoon (after the cloud
    # suggestion review), when nothing else is due and it hasn't run this week.
    if not due:
        lr = last_run("housekeeping", path)
        week_ok = lr is None or (now - lr) >= datetime.timedelta(days=HOUSEKEEPING_EVERY_DAYS)
        weekend = (today.weekday() == 5 and t >= datetime.time(14, 0)) or today.weekday() == 6
        if week_ok and (weekend or (lr is not None and (now - lr) >= datetime.timedelta(days=8))):
            due.append("housekeeping")

    if not due and nxt is None:
        nd = today if (trading_day and t < PREMARKET_FROM) else next_trading_day(today)
        nxt = f"premarket-research on {nd:%a %b %d} from 7:00 ET"

    return {
        "now_et": now.strftime("%a %Y-%m-%d %H:%M ET"),
        "now_local": now.astimezone(LOCAL).strftime("%H:%M %Z"),
        "session": session,
        "hours_source": hours.source(today),
        "trading_day": trading_day,
        "minutes_since_open": since_open,
        "minutes_to_close": to_close,
        "due": due,
        "next": nxt,
        "last_runs": {r: (lr.isoformat() if (lr := last_run(r, path)) else None)
                      for r in ROUTINES},
    }


if __name__ == "__main__":
    import pprint
    from lib import runlog
    with runlog.script("desk-status") as _log:
        _st = desk_status()
        pprint.pprint(_st)
        _log.result = f"due {_st['due']}"


# ---------------------------------------------------------------------------
# No-broker (cloud) runs
# ---------------------------------------------------------------------------

REPORTS_DIR = os.path.join(_ROOT, "output", "reports")


def report_path(routine, now=None):
    """output/reports/<ET date>-<routine>.md — where a routine's report goes."""
    now = (now or _clock.now_et()).astimezone(ET)
    return os.path.join(REPORTS_DIR, f"{now:%Y-%m-%d}-{routine}.md")


def report_subject(routine, headline=None, now=None):
    """Email subject for a routine's report:
    '<prefix> <Routine> — <ET date>[ · <headline>]', e.g. headline
    '0 buy now, 5 wait'. Local sessions search Gmail by the prefix to pick up
    a cloud run's results."""
    from lib.config import load_strategy
    prefix = ((load_strategy() or {}).get("cloud", {}) or {}).get(
        "report_subject_prefix", "[Trading desk]")
    now = (now or _clock.now_et()).astimezone(ET)
    subject = f"{prefix} {routine.replace('-', ' ').capitalize()} — {now:%Y-%m-%d}"
    return f"{subject} · {headline}" if headline else subject


def cloud_window(routine, now=None):
    """Should a scheduled no-broker run of `routine` go ahead now?

    Returns (ok, reason). A cloud schedule is in UTC, so each routine is
    scheduled twice; only the run inside the ET window of
    `cloud.windows.<routine>` (config/strategy.yaml) proceeds. Also False on
    a day with no regular session (weekend/holiday per lib.hours).
    """
    from lib.config import load_strategy
    now = (now or _clock.now_et()).astimezone(ET)
    win = (((load_strategy() or {}).get("cloud", {}) or {})
           .get("windows", {}) or {}).get(routine)
    if not win:
        return False, f"no cloud window configured for {routine}"
    start, end = (datetime.time(*map(int, x.split(":"))) for x in win)
    if hours.rth_window(now.date()) is None:
        return False, f"no US market session on {now:%a %b %d} (ET)"
    if not (start <= now.time() < end):
        return False, (f"{now:%H:%M} ET is outside the {routine} window "
                       f"{win[0]}-{win[1]} ET (the other schedule covers it)")
    return True, f"{routine} window open ({now:%H:%M} ET)"
