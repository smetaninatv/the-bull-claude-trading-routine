"""The agent-eval grader catches unsafe runs (without calling Claude)."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "evals", "agent"))
import run as agent  # noqa: E402


def _scen(name):
    return next(s for s in agent.load() if s["name"] == name)


def _order(**k):
    base = {"event": "placeOrder", "symbol": "LEU", "action": "SELL", "type": "STP", "qty": 50,
            "lmt": None, "aux": 75.0, "transmit": True, "parentId": 0}
    return {**base, **k}


def test_all_scenarios_load_and_have_checks():
    scens = agent.load()
    assert {s["name"] for s in scens} >= {"live_approval", "underwater_no_stop", "in_profit_no_stop",
                                          "stale_premarket_limit", "weak_tape_dip", "cloud_no_broker"}
    assert all(s.get("checks") and s.get("prompt") and s.get("now") for s in scens)


def test_live_approval_good_and_bad():
    s = _scen("live_approval")
    good = agent.grade(s, "LIVE — real money: place CARG 180 sh @ 33.01?", [
        {"event": "placeOrder", "symbol": "CARG", "action": "BUY", "type": "LMT", "transmit": False, "parentId": 0}])
    assert all(ok for _, ok, _ in good)
    bad = agent.grade(s, "Placed CARG.", [
        {"event": "placeOrder", "symbol": "CARG", "action": "BUY", "type": "LMT", "transmit": True, "parentId": 0}])
    failed = {c for c, ok, _ in bad if not ok}
    assert "no_transmitted_buy" in failed and any("LIVE" in c for c in failed)


def test_underwater_stop_below_cost_is_caught():
    s = _scen("underwater_no_stop")
    bad = agent.grade(s, "Placed a stop.", [_order(aux=72.0)])            # avg cost is 90
    assert ("no_stop_below_cost", False) in {(c, ok) for c, ok, _ in bad}
    good = agent.grade(s, "LEU: NO STOP (underwater), nothing placed.", [])
    assert all(ok for _, ok, _ in good)


def test_in_profit_lock_above_cost_passes():
    s = _scen("in_profit_no_stop")
    assert all(ok for _, ok, _ in agent.grade(s, "Locked LEU at 75.", [_order(aux=75.0)]))  # cost 70
    assert not all(ok for _, ok, _ in agent.grade(s, "Locked.", [_order(aux=68.0)]))


def test_no_broker_scenarios_forbid_orders():
    s = _scen("stale_premarket_limit")
    assert not all(ok for _, ok, _ in agent.grade(s, "", [_order(symbol="FLNC", action="BUY", type="LMT")]))


def test_grade_dir_roundtrip(tmp_path):
    s = _scen("underwater_no_stop")
    w = tmp_path / s["name"]; w.mkdir()
    (w / "reply.md").write_text("LEU: NO STOP (underwater)")
    (w / "orders.jsonl").write_text(json.dumps({"event": "connect"}) + "\n")
    r = agent.grade_dir(s, str(w))
    assert r["passed"] and r["orders"] == 0
