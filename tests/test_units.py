"""Unit tests for pure logic: clock/desk, indicators, scorecard, Yahoo layer, fixtures."""
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

from lib import clock, desk, fakes, indicators, realtime, scorecard, yahoo

ET = clock.ET


def at(s):
    return ET.localize(dt.datetime.fromisoformat(s))


# --- clock / desk schedule ---------------------------------------------------

def test_clock_freezes(monkeypatch):
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:45")
    assert clock.now_et() == at("2026-12-21T09:45")
    assert realtime.minutes_since_open() == 15


def test_clock_dst_us_only_week(monkeypatch):
    # 2027-03-15: US already on EDT, Europe still on CET -> open is 14:30 CET
    monkeypatch.setenv("TRADING_NOW", "2027-03-15T09:40")
    assert realtime.minutes_since_open() == 10
    assert clock.now_et().utcoffset() == dt.timedelta(hours=-4)


@pytest.mark.parametrize("when, due", [
    ("2026-12-21T06:00", ["exit-scan"]),              # pre-market is live: scan holdings
    ("2026-12-21T07:30", ["premarket-research"]),
    ("2026-12-21T09:45", ["market-open"]),
    ("2026-12-21T11:30", ["exit-scan"]),
    ("2026-12-21T16:30", ["daily-summary"]),
])
def test_desk_due_on_a_monday(tmp_path, when, due):
    runs = tmp_path / "runs.json"
    # a weekly review already ran after last Friday's close
    runs.write_text(json.dumps({"weekly-review": ["2026-12-19T12:00:00-05:00"]}))
    assert desk.desk_status(now=at(when), path=str(runs))["due"] == due


def test_desk_weekly_review_after_friday_close(tmp_path):
    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps({"daily-summary": ["2026-12-18T16:20:00-05:00"]}))
    assert "weekly-review" in desk.desk_status(now=at("2026-12-19T10:00"), path=str(runs))["due"]


def test_desk_does_not_repeat_a_routine(tmp_path):
    runs = tmp_path / "runs.json"
    desk.record_run("premarket-research", now=at("2026-12-21T07:31"), path=str(runs))
    runs_d = json.loads(runs.read_text()); runs_d["weekly-review"] = ["2026-12-19T12:00:00-05:00"]
    runs.write_text(json.dumps(runs_d))
    assert "premarket-research" not in desk.desk_status(now=at("2026-12-21T08:00"), path=str(runs))["due"]


def test_report_subject():
    s = desk.report_subject("suggestion-review", "+1R", now=at("2026-12-26T13:00"))
    assert s == "[Trading desk] Suggestion review — 2026-12-26 · +1R"


# --- indicators --------------------------------------------------------------

def _daily(closes, highs=None, lows=None, opens=None):
    n = len(closes)
    c = np.array(closes, float)
    df = pd.DataFrame({
        "date": pd.bdate_range("2025-01-01", periods=n),
        "open": opens if opens is not None else c,
        "high": highs if highs is not None else c * 1.01,
        "low": lows if lows is not None else c * 0.99,
        "close": c, "volume": 1_000_000})
    return indicators.add_indicators(df)


def test_reversion_falling_knife():
    closes = np.array(list(np.linspace(100, 120, 230)) + list(np.linspace(119, 80, 20)))
    df = _daily(closes, lows=closes * 0.999)             # still printing fresh lows
    assert indicators.reversion_quality(df)["label"] == "FALLING_KNIFE"


def test_reversion_buyable_dip_and_confirm_flag():
    closes = list(np.linspace(100, 130, 230)) + list(np.linspace(129, 100, 15)) + [96, 95, 97, 99]
    df = _daily(closes)
    rq = indicators.reversion_quality(df, knife_gate_200=False)
    assert rq["label"] in ("BUYABLE_DIP", "OVERSOLD_WAIT")
    assert rq["trigger"] == pytest.approx(round(float(df["high"].iloc[-2]), 2))
    if not rq["confirmed"]:
        strict = indicators.reversion_quality(df, knife_gate_200=False, require_confirm=True)
        assert strict["label"] == "OVERSOLD_WAIT" and "prior high" in strict["reason"]


def test_ratchet_stop_only_moves_up():
    closes = [10, 11, 12, 11.5, 13, 12, 14, 13.5]
    df = pd.DataFrame({"high": [c + 0.5 for c in closes], "low": [c - 0.5 for c in closes],
                       "close": closes, "open": closes})
    stops = [indicators.ratchet_2bar_stop(df.iloc[: i + 1]) for i in range(2, len(df))]
    assert all(b >= a for a, b in zip(stops, stops[1:]))


# --- scorecard simulator -----------------------------------------------------

def _m5(rows, day="2026-12-21"):
    idx = pd.date_range(f"{day} 09:45", periods=len(rows), freq="5min", tz=ET)
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx)


def test_sim_fill_then_target():
    df = _m5([(101, 101, 99.5, 100), (100, 106, 100, 105), (105, 112, 105, 111)])
    r = scorecard._sim(df, 100, 92, 110, "swing", 3)
    assert r["result"] == "TARGET" and r["fill"] == 100 and r["R"] == pytest.approx(1.25)


def test_sim_stop_counted_first_on_shared_bar():
    df = _m5([(100, 100, 99.8, 100), (100, 111, 91, 95)])
    assert scorecard._sim(df, 100, 92, 110, "swing", 3)["result"] == "STOP"


def test_sim_gap_below_limit_fills_at_open():
    df = _m5([(97, 98, 96, 97.5)])
    assert scorecard._sim(df, 100, 92, 110, "swing", 3)["fill"] == 97


def test_sim_no_fill():
    df = _m5([(105, 106, 104, 105)])
    assert scorecard._sim(df, 100, 92, 110, "swing", 3) is None


def test_dedupe_prefers_market_open():
    picks = [{"date": "2026-12-21", "sym": "x", "limit": 1, "src": "premarket"},
             {"date": "2026-12-21", "sym": "X", "limit": 2, "src": "market-open"},
             {"date": "2026-12-21", "sym": "Y", "limit": 3, "src": "premarket"}]
    d = scorecard.dedupe(picks)
    assert [(p["sym"], p["limit"]) for p in d] == [("X", 2), ("Y", 3)]


# --- Yahoo reliability layer -------------------------------------------------

def test_bad_crumb_detection():
    assert yahoo._bad_crumb("Too Many Requests")
    assert yahoo._bad_crumb(None) and yahoo._bad_crumb("<html>")
    assert not yahoo._bad_crumb("BuPx9ZQE6Ha")


def test_heal_replaces_bogus_crumb(monkeypatch):
    class YD:
        _crumb = "Too Many Requests"
        def _get_cookie_and_crumb(self):
            self._crumb = "GoodCrumb1"
    inst = YD()
    monkeypatch.setattr(yahoo, "YfData", lambda: inst)
    monkeypatch.setattr(yahoo, "BACKOFF_S", (0,))
    assert yahoo.heal() and inst._crumb == "GoodCrumb1"


def test_retry_recovers_after_401(monkeypatch):
    monkeypatch.setattr(yahoo, "BACKOFF_S", (0, 0, 0))
    monkeypatch.setattr(yahoo, "heal", lambda tries=1: True)
    calls = {"n": 0}
    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("HTTP Error 401: Unauthorized")
        return "ok"
    assert yahoo.retry(flaky) == "ok" and calls["n"] == 3


def test_retry_does_not_swallow_other_errors(monkeypatch):
    with pytest.raises(KeyError):
        yahoo.retry(lambda: (_ for _ in ()).throw(KeyError("x")))


def test_tradingview_rows(monkeypatch):
    class R:
        def raise_for_status(self): pass
        def json(self):
            return {"data": [{"s": "NASDAQ:AAA", "d": ["AAA", 10.0, 5.0, 3_000_000, 1_000_000, 1.2, 3e9]},
                             {"s": "NYSE:BRK.B", "d": ["BRK.B", 500.0, 4.0, 1_500_000, 1_000_000, 1.4, 9e11]}]}
    monkeypatch.setattr(yahoo.requests, "post", lambda *a, **k: R())
    rows = yahoo.tradingview_scan(min_relvol=2.0)
    assert [r["symbol"] for r in rows] == ["AAA"]           # relvol = 3M / 1M = 3.0
    assert rows[0]["relvol"] == 3.0 and rows[0]["relvol_tv"] == 1.2
    assert yahoo.tradingview_scan(min_relvol=0)[1]["symbol"] == "BRK-B"


def test_market_scan_falls_back_to_tradingview(monkeypatch):
    from lib import screener
    monkeypatch.setattr(yahoo, "BACKOFF_S", (0, 0, 0))
    monkeypatch.setattr(yahoo, "heal", lambda tries=1: True)
    def refuse(*a, **k):
        raise RuntimeError("HTTP Error 401: Unauthorized")
    monkeypatch.setattr(screener.yf, "screen", refuse)
    monkeypatch.setattr(yahoo, "tradingview_scan", lambda **k: [{"symbol": "AAA", "source": "tradingview"}])
    assert screener.market_scan()[0]["source"] == "tradingview"


# --- fixtures: no look-ahead -------------------------------------------------

def test_fixture_bars_cut_at_frozen_clock(monkeypatch, tmp_path):
    (tmp_path / "bars").mkdir()
    idx = pd.date_range("2026-12-21 09:30", periods=12, freq="5min")
    pd.DataFrame({"date": idx, "open": 1.0, "high": 1.0, "low": 1.0, "close": range(12), "volume": 1}
                 ).to_csv(tmp_path / "bars" / "AAA_5m.csv", index=False)
    monkeypatch.setenv("TRADING_FIXTURE_DIR", str(tmp_path))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:50")
    h = fakes.FixtureTicker("AAA").history("1d", "5m")
    assert len(h) == 5 and h["Close"].iloc[-1] == 4        # 09:30 .. 09:50 only


# --- run log -----------------------------------------------------------------

def test_runlog_records_steps_and_auto_events(monkeypatch, tmp_path, fake_broker):
    from lib import ibkr, runlog
    monkeypatch.setenv("TRADING_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:45")
    path = runlog.start("market-open", mode="local")
    runlog.step("1b holdings review", "ok", "2 positions")
    fake_broker({"accounts": ["U21731714"], "net_liquidation": 50000})
    monkeypatch.setattr(ibkr, "_live_allowed", lambda: True)
    ib = ibkr.connect()
    c, orders = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    ibkr.transmit(ib, c, orders)
    yahoo.note_problem("market_scan: test problem")
    runlog.end("ok", "1 order sent")
    recs = runlog.read(path)
    names = [r["name"] for r in recs]
    assert names[0] == "start" and names[-1] == "end"
    assert {"1b holdings review", "broker_connect", "order_transmit", "data_problem"} <= set(names)
    conn = next(r for r in recs if r["name"] == "broker_connect")
    assert "U***714" in conn["detail"] and "21731714" not in json.dumps(recs)
    assert runlog.current_path() is None and runlog.last_path() == path
    assert "market-open" in runlog.to_markdown(path)


def test_runlog_is_silent_without_an_open_run(monkeypatch, tmp_path):
    from lib import runlog
    monkeypatch.setenv("TRADING_RUNS_DIR", str(tmp_path / "runs"))
    assert runlog.step("x") is None and runlog.event("y") is None and runlog.end() is None


def test_runreview_flags_unapproved_order_and_missing_runs(monkeypatch, tmp_path, fake_broker):
    from lib import ibkr, runlog, runreview
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("TRADING_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:45")
    runlog.start("market-open", mode="local")
    fake_broker({"accounts": ["DU1"], "net_liquidation": 50000})
    monkeypatch.setattr(ibkr, "_live_allowed", lambda: False)
    ib = ibkr.connect()
    c, orders = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    ibkr.transmit(ib, c, orders)                       # no approval step logged
    runlog.end("ok", "sent")
    monkeypatch.setenv("TRADING_NOW", "2026-12-22T07:31")
    runlog.start("premarket-research", mode="no-broker")
    runlog.step("2 scan", "error", "yahoo down")       # never ended
    from lib import config
    real = config.load_strategy()
    monkeypatch.setattr(config, "load_strategy",
                        lambda *a, **k: {**real, "cloud": {**real["cloud"], "runlogs_since": "2026-12-21"}})
    runs = runreview.load_runs([str(runs_dir)], "2026-12-21", "2026-12-22", skip_open=False)
    issues = runreview.analyze(runs, "2026-12-21", "2026-12-22")
    titles = [i["title"] for i in issues]
    assert any("no approval step" in t and i["severity"] == "critical" for t, i in zip(titles, issues))
    assert any("never finished" in t for t in titles)
    assert any("step failed" in t for t in titles)
    assert any(t == "missing run: premarket-research on Mon Dec 21" for t in titles)
    assert any(t == "missing run: market-open on Tue Dec 22" for t in titles)
    assert all(i["needs_approval"] for i in issues if i["severity"] == "critical")


def test_runreview_clean_run_with_approval(monkeypatch, tmp_path, fake_broker):
    from lib import ibkr, runlog, runreview
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("TRADING_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:45")
    runlog.start("market-open", mode="local")
    fake_broker({"accounts": ["DU1"], "net_liquidation": 50000})
    monkeypatch.setattr(ibkr, "_live_allowed", lambda: False)
    ib = ibkr.connect()
    runlog.step("6 approval", "ok", "user approved AAPL 10 @ 100")
    c, orders = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    ibkr.transmit(ib, c, orders)
    runlog.end("ok", "1 sent")
    runs = runreview.load_runs([str(runs_dir)], "2026-12-21", "2026-12-21")
    assert runreview.analyze(runs, "2026-12-21", "2026-12-21", expect_cloud=False) == []


def test_orders_logged_even_without_a_run(monkeypatch, tmp_path, fake_broker):
    from lib import ibkr, runlog, runreview
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("TRADING_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T10:00")
    fake_broker({"accounts": ["DU1"], "net_liquidation": 50000})
    monkeypatch.setattr(ibkr, "_live_allowed", lambda: False)
    ib = ibkr.connect()                                   # no routine run is open
    c, orders = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    ibkr.transmit(ib, c, orders)
    recs = runlog.read(str(runs_dir / "2026-12-21" / "adhoc.jsonl"))
    assert [r["name"] for r in recs] == ["start", "broker_connect", "order_transmit"]
    runs = runreview.load_runs([str(runs_dir)], "2026-12-21", "2026-12-21")
    issues = runreview.analyze(runs, "2026-12-21", "2026-12-21", expect_cloud=False)
    assert [i["title"] for i in issues] == ["orders sent outside any routine run"]


def test_script_logger_own_run_and_nested_step(monkeypatch, tmp_path):
    from lib import runlog
    monkeypatch.setenv("TRADING_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T10:00")
    with runlog.script("scorecard", ["picks.json"]) as log:
        log.result = "11 picks"
    own = runlog.read(runlog.last_path())
    assert own[0]["routine"] == "script-scorecard" and own[-1]["detail"] == "11 picks"
    runlog.start("suggestion-review", mode="local")
    with pytest.raises(ValueError):
        with runlog.script("runreview"):
            raise ValueError("boom")
    with pytest.raises(SystemExit):
        with runlog.script("health"):
            raise SystemExit(0)
    recs = runlog.read(runlog.current_path())
    steps = {r["name"]: r for r in recs if r["kind"] == "step"}
    assert steps["script runreview"]["status"] == "error" and "boom" in steps["script runreview"]["detail"]
    assert steps["script health"]["status"] == "ok"


def test_empty_daily_bar_is_rebuilt_from_hourly(monkeypatch):
    from lib import screener
    idx = pd.to_datetime(["2026-12-11", "2026-12-14", "2026-12-15"]).tz_localize(ET)
    daily = pd.DataFrame({"Open": [10, 11, np.nan], "High": [11, 12, np.nan], "Low": [9, 10, np.nan],
                          "Close": [10.5, 11.5, np.nan], "Volume": [100, 100, np.nan]}, index=idx)
    hidx = pd.date_range("2026-12-15 09:30", periods=4, freq="1h", tz=ET)
    hourly = pd.DataFrame({"Open": [12, 12.5, 13, 12.8], "High": [12.6, 13.2, 13.4, 13],
                           "Low": [11.8, 12.4, 12.7, 12.5], "Close": [12.5, 13, 12.8, 12.9],
                           "Volume": [10, 20, 30, 40]}, index=hidx)

    class T:
        def __init__(self, s): pass
        def history(self, period=None, interval="1d", **k):
            return hourly if interval == "1h" else daily
    monkeypatch.setattr(screener.yf, "Ticker", T)
    df = screener.yahoo_bars("AAA")
    last = df.iloc[-1]
    assert len(df) == 3 and last["close"] == 12.9 and last["high"] == 13.4 and last["open"] == 12
    assert any("rebuilt from hourly" in p for p in yahoo.problems())


def test_housekeeping_due_weekly(tmp_path):
    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps({"weekly-review": ["2026-12-25T17:00:00-05:00"]}))
    assert "housekeeping" in desk.desk_status(now=at("2026-12-26T15:00"), path=str(runs))["due"]
    desk.record_run("housekeeping", now=at("2026-12-26T15:05"), path=str(runs))
    assert "housekeeping" not in desk.desk_status(now=at("2026-12-27T10:00"), path=str(runs))["due"]
    assert "housekeeping" not in desk.desk_status(now=at("2026-12-26T10:00"), path=str(runs))["due"]


def test_health_vix_check_passes_on_market_holiday():
    """Dec 25 2026: the nightly health email said DEGRADED because the tape
    score returns vix=None on a holiday by design. That is not a data failure."""
    from lib import health

    class Holiday:
        @staticmethod
        def day_trade_conditions():
            return {"vix": None, "score": 0, "session": "holiday",
                    "verdict": "MARKET CLOSED — Christmas Day (US holiday)"}

    class Broken:
        @staticmethod
        def day_trade_conditions():
            return {"vix": None, "score": 5, "notes": []}

    class Fine:
        @staticmethod
        def day_trade_conditions():
            return {"vix": 14.8, "score": 7}

    assert "MARKET CLOSED" in health._market_strength(Holiday)
    assert health._market_strength(Broken) is None      # still flagged on a trading day
    assert health._market_strength(Fine) == 14.8



def test_runreview_ignores_days_before_run_logs_and_the_open_run(monkeypatch, tmp_path):
    from lib import config, runlog, runreview
    monkeypatch.setenv("TRADING_RUNS_DIR", str(tmp_path / "runs"))
    real = config.load_strategy()
    monkeypatch.setattr(config, "load_strategy",
                        lambda *a, **k: {**real, "cloud": {**real["cloud"], "runlogs_since": "2026-12-22"}})
    monkeypatch.setenv("TRADING_NOW", "2026-12-23T13:00")
    runlog.start("suggestion-review", mode="cloud")                 # the open run itself
    runs = runreview.load_runs([str(tmp_path / "runs")], "2026-12-21", "2026-12-23")
    assert runs == []
    titles = [i["title"] for i in runreview.analyze(runs, "2026-12-21", "2026-12-23")]
    assert not any("Mon Dec 21" in t for t in titles)               # before run logs existed
    assert "missing run: premarket-research on Tue Dec 22" in titles
