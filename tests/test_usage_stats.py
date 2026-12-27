"""Usage/cost measurement from transcripts and the weekly statistics."""
import json
import os

import pytest

from lib import runlog, runstats, usage


def _transcript(path, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def _msg(mid, ts, model="claude-opus-5-5", inp=10, w1h=1000, cr=50000, out=200, ws=0, sub=False):
    return {"type": "assistant", "timestamp": ts, "isSidechain": sub,
            "message": {"id": mid, "model": model, "usage": {
                "input_tokens": inp, "cache_read_input_tokens": cr, "output_tokens": out,
                "cache_creation_input_tokens": w1h,
                "cache_creation": {"ephemeral_1h_input_tokens": w1h, "ephemeral_5m_input_tokens": 0},
                "server_tool_use": {"web_search_requests": ws}}}}


def test_calls_dedupe_window_and_cost(tmp_path, monkeypatch):
    t = tmp_path / "transcripts"
    _transcript(str(t / "s1.jsonl"), [
        _msg("m1", "2026-12-21T14:45:00Z"), _msg("m1", "2026-12-21T14:45:00Z"),   # same call twice
        _msg("m2", "2026-12-21T14:50:00Z", ws=2),
        _msg("m3", "2026-12-21T18:00:00Z"),                                         # outside window
        {"type": "assistant", "timestamp": "2026-12-21T14:46:00Z",
         "message": {"id": "x", "model": "<synthetic>", "usage": {"output_tokens": 0}}}])
    _transcript(str(t / "s1" / "subagents" / "a.jsonl"),
                [_msg("m4", "2026-12-21T14:47:00Z", model="claude-sonnet-5-5", sub=True)])
    monkeypatch.setenv("TRADING_TRANSCRIPTS_DIR", str(t))
    start, end = usage._parse_ts("2026-12-21T09:40"), usage._parse_ts("2026-12-21T10:30")
    s = usage.for_window(start, end)
    tot = s["total"]
    assert tot["calls"] == 3 and tot["subagent_calls"] == 1 and tot["web_search"] == 2
    opus = (10 * 4 + 1000 * 8 + 50000 * 0.2 + 200 * 20) / 1e6
    sonnet = (10 * 2 + 1000 * 4 + 50000 * 0.1 + 200 * 10) / 1e6
    assert tot["cost_usd"] == pytest.approx(round(2 * opus + sonnet + 2 * 10 / 1000, 4))
    assert tot["cache_read_share"] == pytest.approx(150000 / (30 + 3000 + 150000), abs=1e-4)
    assert s["unpriced_models"] == []


def test_runlog_end_records_duration_and_cost(tmp_path, monkeypatch):
    t = tmp_path / "transcripts"
    _transcript(str(t / "s.jsonl"), [_msg("m1", "2026-12-21T14:46:00Z")])
    monkeypatch.setenv("TRADING_TRANSCRIPTS_DIR", str(t))
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:45")
    path = runlog.start("market-open", mode="cloud")
    monkeypatch.setenv("TRADING_NOW", "2026-12-21T09:49")
    runlog.end("ok", "done")
    e = runlog.read(path)[-1]
    assert e["duration_s"] == 240 and e["calls"] == 1 and e["cost_usd"] > 0
    assert set(e["tokens"]) == set(usage.TOKEN_KEYS)


def test_percentiles_and_robust_outliers():
    xs = [10, 11, 12, 12, 13, 14, 15, 200]
    assert runstats.pctl(xs, 50) == 12.5
    assert runstats.pctl([1, 2, 3, 4], 90) == pytest.approx(3.7)
    out = runstats.mad_outliers(xs, [f"r{i}" for i in range(len(xs))])
    assert [o[0] for o in out] == ["r7"]                       # only the 200
    assert runstats.mad_outliers([1, 2, 300], ["a", "b", "c"]) == []   # n < 5: no claim


def test_small_samples_get_no_tail_percentiles():
    d = runstats._dist([5.0, 7.0, 9.0])
    assert "p90" not in d and d["median"] == 7.0 and d["max"] == 9.0
    d = runstats._dist(list(range(1, 21)), with_mean=True)
    assert "p95" in d and d["mean"] == 10.5


def test_group_stats_and_week_over_week(monkeypatch, tmp_path):
    def run(rid, routine, dur, cost, status="ok"):
        return {"run_id": rid, "routine": routine, "mode": "cloud", "day": "2026-12-21", "status": status,
                "duration_s": dur, "cost_usd": cost, "tokens": {"output": 100, "cache_read": 1000},
                "calls": 5, "cache_read_share": 0.9, "by_model": {"claude-opus-5-5": {"cost_usd": cost}},
                "steps": [("1 scan", dur / 2)]}
    cur = runstats.group_stats([run(f"c{i}", "market-open", 200 + i, 1.0 + i / 10) for i in range(5)]
                               + [run("c9", "market-open", 900, 9.0, "error")])
    prev = runstats.group_stats([run(f"p{i}", "market-open", 100 + i, 0.5) for i in range(4)])
    s = cur["market-open"]
    assert s["n"] == 6 and s["ok"] == 5 and s["cost_per_ok_run"] == pytest.approx(1.2)
    assert [o[0] for o in s["outliers"]["duration"]] == ["c9"]
    ch = runstats.wow(cur, prev)["market-open"]
    assert ch["duration_s"] > 0 and ch["cost_usd"] > 0
    md = runstats.to_markdown(cur, runstats.wow(cur, prev), "2026-12-21", "2026-12-26")
    assert "market-open" in md and "Outliers" in md and "c9" in md
