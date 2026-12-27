import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """No test touches a broker, the network clock, or the real output/ files."""
    for k in ("TRADING_BROKER", "TRADING_DATA", "TRADING_FIXTURE_DIR", "TRADING_NOW",
              "TRADING_FAKE_STATE", "TRADING_FAKE_LOG", "TRADING_EVAL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TRADING_RUNS_DIR", str(tmp_path / "runs"))   # never write output/runs
    monkeypatch.setenv("TRADING_TRANSCRIPTS_DIR", str(tmp_path / "transcripts"))  # never read real ones
    from lib import config, hours
    monkeypatch.setattr(config, "EQUITY_CACHE", str(tmp_path / "equity.json"))
    # IBKR hours cache: tests use the standard-hours fallback (same as CI)
    monkeypatch.setattr(hours, "CACHE_PATH", str(tmp_path / "market_hours.json"))
    yield


@pytest.fixture
def fake_broker(monkeypatch, tmp_path):
    """Turn on the fake Gateway. Call with a state dict; returns the log path."""
    def _make(state=None):
        st = tmp_path / "state.json"
        st.write_text(json.dumps(state or {"accounts": ["DU111"], "net_liquidation": 50000}))
        log = tmp_path / "orders.jsonl"
        monkeypatch.setenv("TRADING_BROKER", "fake")
        monkeypatch.setenv("TRADING_FAKE_STATE", str(st))
        monkeypatch.setenv("TRADING_FAKE_LOG", str(log))
        return str(log)
    return _make
