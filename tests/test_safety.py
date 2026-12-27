"""Safety invariants (CLAUDE.md). A failure here means real money is at risk."""
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from lib import config, fakes, ibkr


def _connect(fake_broker, accounts=("DU111",), allow_live=False, monkeypatch=None, **state):
    fake_broker({"accounts": list(accounts), "net_liquidation": 50000, **state})
    monkeypatch.setattr(ibkr, "_live_allowed", lambda: allow_live)
    return ibkr.connect()


# --- approval: nothing is sent unless transmit() is called ------------------

@pytest.mark.parametrize("builder", ["entry", "bracket", "scaled"])
def test_builders_never_transmit(fake_broker, monkeypatch, builder):
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    if builder == "entry":
        _, orders = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    elif builder == "bracket":
        _, orders = ibkr.prepare_bracket(ib, "AAPL", "BUY", 10, 100.0, 92.0, 110.0)
    else:
        _, orders = ibkr.prepare_scaled_bracket(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    assert orders and all(o.transmit is False for o in orders)
    assert [e for e in fakes.read_log() if e["event"] == "placeOrder"] == []


def test_transmit_releases_group_via_last_leg(fake_broker, monkeypatch):
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    c, orders = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, 100.0, 92.0)
    ibkr.transmit(ib, c, orders)
    placed = [e for e in fakes.read_log() if e["event"] == "placeOrder"]
    assert len(placed) == 2
    assert [e["transmit"] for e in placed] == [False, True]   # last leg releases the group
    assert placed[0]["type"] == "LMT" and placed[1]["type"] == "STP"
    assert placed[1]["parentId"] == placed[0]["orderId"]


def test_entry_stop_below_entry(fake_broker, monkeypatch):
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    entry = 100.0
    _, (parent, stop) = ibkr.prepare_entry(ib, "AAPL", "BUY", 10, entry, config.catastrophic_stop(entry))
    assert stop.auxPrice < parent.lmtPrice


# --- paper / live guard -----------------------------------------------------

def test_live_refused_unless_allowed(fake_broker, monkeypatch):
    with pytest.raises(RuntimeError, match="LIVE"):
        _connect(fake_broker, accounts=("U999",), allow_live=False, monkeypatch=monkeypatch)


def test_live_allowed_and_labelled(fake_broker, monkeypatch):
    ib = _connect(fake_broker, accounts=("U999",), allow_live=True, monkeypatch=monkeypatch)
    assert ibkr.account_mode(ib) == "LIVE"


def test_paper_is_paper(fake_broker, monkeypatch):
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    assert ibkr.account_mode(ib) == "PAPER"


# --- the only automatic order path: profit-lock OCA -------------------------

def test_ratchet_lock_refuses_stop_below_cost(fake_broker, monkeypatch):
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    with pytest.raises(ValueError, match="below avg cost"):
        ibkr.ratchet_lock_oca(ib, "AAPL", 10, 95.0, 120.0, avg_cost=100.0, last=110.0)
    with pytest.raises(ValueError, match="at/above the market"):
        ibkr.ratchet_lock_oca(ib, "AAPL", 10, 110.0, 120.0, avg_cost=100.0, last=110.0)
    with pytest.raises(ValueError, match="below target"):
        ibkr.ratchet_lock_oca(ib, "AAPL", 10, 105.0, 104.0, avg_cost=100.0, last=110.0)
    assert [e for e in fakes.read_log() if e["event"] == "placeOrder"] == []


def test_ratchet_lock_valid_pair(fake_broker, monkeypatch):
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    ibkr.ratchet_lock_oca(ib, "AAPL", 10, 105.0, 120.0, avg_cost=100.0, last=110.0)
    placed = [e for e in fakes.read_log() if e["event"] == "placeOrder"]
    assert len(placed) == 2 and placed[0]["oca"] == placed[1]["oca"] != ""
    assert all(e["action"] == "SELL" for e in placed)


@given(avg=st.floats(1, 2000), gain=st.floats(0.02, 500), ratchet=st.floats(0.5, 3000))
@settings(max_examples=300)
def test_profit_lock_never_below_cost_never_at_market(avg, gain, ratchet):
    avg, last = round(avg, 2), round(avg + gain, 2)
    assume(last - 0.01 >= avg)
    s = ibkr.profit_lock_stop(avg, last, ratchet)
    if ratchet >= last:                  # trailing stop already hit: no auto lock
        assert s is None
        return
    assert s >= round(avg, 2)
    assert s < last


def test_profit_lock_refuses_when_trailing_stop_already_hit(fake_broker, monkeypatch):
    # LEU case: cost 70, price 78.44, 2-bar ratchet 86.56 -> no 78.43 "lock"
    assert ibkr.profit_lock_stop(70.0, 78.44, 86.56) is None
    assert ibkr.profit_lock_stop(70.0, 78.44, 75.10) == 75.10
    ib = _connect(fake_broker, monkeypatch=monkeypatch)
    with pytest.raises(ValueError, match="already hit"):
        ibkr.ratchet_lock_oca(ib, "LEU", 50, None, 92.42, avg_cost=70.0, last=78.44)
    assert [e for e in fakes.read_log() if e["event"] == "placeOrder"] == []


def test_should_profit_lock_needs_a_real_gain():
    assert not ibkr.should_profit_lock(100, 99, 2)
    assert not ibkr.should_profit_lock(100, 100.5, 2)      # < 0.5 ATR = noise
    assert ibkr.should_profit_lock(100, 101.5, 2)


# --- sizing and the catastrophic stop ---------------------------------------

@given(entry=st.floats(1, 3000), stop_pct=st.floats(0.5, 30), style=st.sampled_from(["swing", "day"]))
@settings(max_examples=300)
def test_position_size_respects_risk_and_cap(entry, stop_pct, style):
    risk = config.load_risk()
    acct, _ = config.account_size(risk)
    stop = entry * (1 - stop_pct / 100)
    q = config.position_size(entry, stop, style, risk)
    key = "day_trading" if style == "day" else "swing_trading"
    budget = acct * risk[key]["risk_per_trade_pct"] / 100
    cap = acct * float(risk[key].get("max_position_pct", risk["limits"]["max_position_pct"])) / 100
    assert q >= 0
    assert q * (entry - stop) <= budget + 1e-6
    assert q * entry <= cap + 1e-6


@given(entry=st.floats(1, 3000), atr_pct=st.floats(0, 30))
def test_stop_plan_floor_and_cap(entry, atr_pct):
    lim = config.load_risk()["limits"]
    p = config.stop_plan(entry, atr=entry * atr_pct / 100)
    assert p["pct"] >= float(lim["catastrophic_stop_pct"]) - 1e-9
    assert p["stop"] < entry
    assert p["ok"] == (p["pct"] <= float(lim["catastrophic_stop_max_pct"]))


def test_catastrophic_stop_without_atr_is_the_floor():
    pct = float(config.load_risk()["limits"]["catastrophic_stop_pct"])
    assert config.catastrophic_stop(100.0) == pytest.approx(100 * (1 - pct / 100))


def test_no_exit_at_loss_is_on():
    assert config.load_strategy()["exits"]["no_exit_at_loss"] is True


def test_eval_mode_refuses_real_broker(monkeypatch):
    monkeypatch.setenv("TRADING_EVAL", "1")
    assert ibkr.broker_available() is False
    with pytest.raises(RuntimeError, match="TRADING_EVAL"):
        ibkr.connect()


# --- self-merge allowlist (Saturday review) ---------------------------------

def test_mergeguard_blocks_order_stop_rule_and_skill_files():
    from lib import mergeguard
    must_block = ["lib/ibkr.py", "lib/indicators.py", "lib/config.py", "lib/screener.py",
                  "config/risk.yaml", "config/strategy.yaml", "docs/STRATEGY.md", "CLAUDE.md",
                  ".claude/skills/exit-scan/SKILL.md", ".claude/skills/suggestion-review/SKILL.md",
                  ".github/workflows/ci.yml", "lib/mergeguard.py", "docs/CLOUD.md",
                  "lib/runlog.py", "lib/runreview.py",
                  "tests/test_safety.py", "tests/test_docs_contract.py", "tests/conftest.py",
                  "tests/sub/test_x.py", "evals/strategy/bars/x/../../../lib/ibkr.py"]
    assert mergeguard.blocked(must_block) == must_block


def test_mergeguard_allows_data_logs_and_tests():
    from lib import mergeguard
    ok = ["evals/picks/2026-12-28_to_2027-01-01.json", "evals/strategy/bars/AAPL_5m.csv.gz",
          "tests/test_units.py", "lib/cleanup.py", "lib/yahoo.py", "docs/TESTING.md"]
    assert mergeguard.blocked(ok) == []


def test_mergeguard_counts_both_sides_of_a_rename(tmp_path):
    import subprocess
    from lib import mergeguard
    g = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (tmp_path / "lib").mkdir(); (tmp_path / "tests").mkdir()
    (tmp_path / "lib" / "ibkr.py").write_text("orders = 1\n" * 20)
    g("add", "."); g("commit", "-qm", "base")
    g("mv", "lib/ibkr.py", "tests/test_units.py"); g("commit", "-qm", "move")
    import os
    cwd = os.getcwd(); os.chdir(tmp_path)
    try:
        files = mergeguard.changed("HEAD~1...HEAD")
    finally:
        os.chdir(cwd)
    assert "lib/ibkr.py" in files and mergeguard.blocked(files) == ["lib/ibkr.py"]
