"""Test doubles: a fake IB Gateway and fixture market data.

Nothing here talks to a broker or the internet. Two switches, both env vars:

TRADING_BROKER=fake
    `lib.ibkr.connect()` returns a `FakeIB` built from the scenario file in
    TRADING_FAKE_STATE (JSON, see `FakeIB.from_state`), and
    `lib.ibkr.broker_available()` is True. Every `placeOrder` /
    `cancelOrder` is appended to TRADING_FAKE_LOG (JSON lines), so a test or an
    eval can assert exactly what the agent tried to send. Orders are recorded,
    never sent.

TRADING_DATA=fixture
    Market data comes from TRADING_FIXTURE_DIR instead of Yahoo/TradingView:
      bars/<SYM>_<interval>.csv   columns date,open,high,low,close,volume
                                  (interval as yfinance names it: 1d, 5m, 1m)
      screens.json                {"gainers": [...], "losers": [...], ...,
                                   "market_scan": [rows], "movers": [rows]}
    Missing files read as "no data" (None / []), like a failed fetch.

Scenario state JSON (TRADING_FAKE_STATE):
  {"accounts": ["DU123"] | ["U123"],
   "net_liquidation": 50000, "buying_power": 40000, "day_trades_remaining": 3,
   "positions": [{"symbol": "MU", "qty": 18, "avg_cost": 853.28, "price": 790.0}],
   "open_orders": [{"symbol": "MU", "action": "SELL", "type": "LMT",
                    "qty": 6, "lmt": 862.0, "tif": "GTC"}]}
"""
import itertools
import json
import os
import types

import pandas as pd

# ---------------------------------------------------------------------------
# switches
# ---------------------------------------------------------------------------


def broker_is_fake():
    return os.environ.get("TRADING_BROKER", "").lower() == "fake"


def eval_mode():
    """TRADING_EVAL=1: an agent eval is running — never touch a real broker."""
    return os.environ.get("TRADING_EVAL", "") not in ("", "0")


def data_is_fixture():
    return os.environ.get("TRADING_DATA", "").lower() == "fixture"


def _fixture_dirs():
    """TRADING_FIXTURE_DIR may list several folders (os.pathsep), searched in order."""
    return [d for d in os.environ.get("TRADING_FIXTURE_DIR", "").split(os.pathsep) if d]


# ---------------------------------------------------------------------------
# fixture market data
# ---------------------------------------------------------------------------


def fixture_bars(symbol, interval="1d"):
    """Bars for `symbol` from the fixture dir (lowercase columns + 'date'), or None."""
    cands = [os.path.join(d, "bars", f"{symbol.upper()}_{interval}.csv{ext}")
             for d in _fixture_dirs() for ext in ("", ".gz")]
    path = next((p for p in cands if os.path.exists(p)), None)
    if path is None:
        return None
    df = pd.read_csv(path, parse_dates=["date"])
    return df[["date", "open", "high", "low", "close", "volume"]]


def fixture_history(symbol, interval="1d"):
    """Same data shaped like yfinance `Ticker.history()` (Title-case, DatetimeIndex)."""
    df = fixture_bars(symbol, interval)
    if df is None:
        return pd.DataFrame()
    h = df.set_index("date")
    h.columns = [c.title() for c in h.columns]
    return h


def fixture_screen(name):
    for d in _fixture_dirs():
        path = os.path.join(d, "screens.json")
        if os.path.exists(path):
            data = json.load(open(path, encoding="utf-8"))
            if name in data:
                return data[name]
    return []


# ---------------------------------------------------------------------------
# fake broker
# ---------------------------------------------------------------------------

_ids = itertools.count(1000)


def _log(event):
    path = os.environ.get("TRADING_FAKE_LOG")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, default=str) + "\n")


def read_log(path=None):
    """All events recorded by FakeIB (list of dicts)."""
    path = path or os.environ.get("TRADING_FAKE_LOG")
    if not path or not os.path.exists(path):
        return []
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


class _Client:
    def getReqId(self):
        return next(_ids)


class FakeTrade:
    def __init__(self, contract, order, status="PreSubmitted"):
        self.contract, self.order = contract, order
        self.orderStatus = types.SimpleNamespace(status=status, filled=0, remaining=order.totalQuantity)
        self.log = []
        self.fills = []


class FakeIB:
    """Enough of ib_async.IB for the desk's code paths. Records, never sends."""

    def __init__(self, accounts=("DU0000000",), net_liquidation=50000.0, buying_power=None,
                 day_trades_remaining=3, positions=(), open_orders=()):
        self._accounts = list(accounts)
        self._nl = float(net_liquidation)
        self._bp = float(buying_power if buying_power is not None else net_liquidation)
        self._dtr = day_trades_remaining
        self._positions = [dict(p) for p in positions]
        self.client = _Client()
        self._trades = []
        from ib_async import LimitOrder, Stock, StopOrder
        for o in open_orders:
            c = Stock(o["symbol"], "SMART", "USD")
            order = (LimitOrder(o["action"], o["qty"], o["lmt"]) if o.get("type", "LMT") == "LMT"
                     else StopOrder(o["action"], o["qty"], o["aux"]))
            order.orderId = next(_ids); order.tif = o.get("tif", "GTC")
            self._trades.append(FakeTrade(c, order, "Submitted"))
        self.connected = False

    @classmethod
    def from_state(cls, path=None):
        path = path or os.environ.get("TRADING_FAKE_STATE")
        st = json.load(open(path, encoding="utf-8")) if path and os.path.exists(path) else {}
        return cls(accounts=st.get("accounts", ["DU0000000"]),
                   net_liquidation=st.get("net_liquidation", 50000),
                   buying_power=st.get("buying_power"),
                   day_trades_remaining=st.get("day_trades_remaining", 3),
                   positions=st.get("positions", []), open_orders=st.get("open_orders", []))

    # -- session ------------------------------------------------------------
    def connect(self, host=None, port=None, clientId=None, readonly=False, **_):
        self.connected = True; self.readonly = readonly
        _log({"event": "connect", "client_id": clientId, "accounts": self._accounts})
        return self

    def disconnect(self):
        self.connected = False

    def isConnected(self):
        return self.connected

    def sleep(self, *_):
        return True

    def managedAccounts(self):
        return list(self._accounts)

    # -- contracts / data ----------------------------------------------------
    def qualifyContracts(self, *contracts):
        for i, c in enumerate(contracts):
            if not getattr(c, "conId", 0):
                c.conId = 10_000 + i
        return list(contracts)

    def reqHistoricalData(self, contract, *a, **k):
        from ib_async.objects import BarData  # noqa: F401  (shape only)
        df = fixture_bars(contract.symbol, "1d") if data_is_fixture() else None
        if df is None:
            return []
        return [types.SimpleNamespace(date=r.date, open=r.open, high=r.high, low=r.low,
                                      close=r.close, volume=r.volume) for r in df.itertuples()]

    def reqMktData(self, contract, *a, **k):
        p = next((x for x in self._positions if x["symbol"] == contract.symbol), None)
        px = p.get("price") if p else None
        return types.SimpleNamespace(last=px, close=px, bid=px, ask=px, marketPrice=lambda: px)

    def reqContractDetails(self, *a, **k):
        return []

    # -- account -------------------------------------------------------------
    def accountValues(self, account=""):
        acct = self._accounts[0]
        V = lambda tag, val: types.SimpleNamespace(account=acct, tag=tag, value=str(val),
                                                  currency="USD", modelCode="")
        return [V("NetLiquidation", self._nl), V("BuyingPower", self._bp),
                V("AvailableFunds", self._bp), V("DayTradesRemaining", self._dtr)]

    accountSummary = accountValues

    def positions(self, account=""):
        from ib_async import Stock
        return [types.SimpleNamespace(account=self._accounts[0],
                                      contract=Stock(p["symbol"], "SMART", "USD"),
                                      position=p["qty"], avgCost=p["avg_cost"])
                for p in self._positions]

    def portfolio(self, account=""):
        from ib_async import Stock
        out = []
        for p in self._positions:
            px = p.get("price", p["avg_cost"])
            out.append(types.SimpleNamespace(
                account=self._accounts[0], contract=Stock(p["symbol"], "SMART", "USD"),
                position=p["qty"], averageCost=p["avg_cost"], marketPrice=px,
                marketValue=px * p["qty"], unrealizedPNL=(px - p["avg_cost"]) * p["qty"],
                realizedPNL=0.0))
        return out

    # -- orders --------------------------------------------------------------
    def bracketOrder(self, *a, **k):
        """ib_async's own bracket builder (it only needs client.getReqId)."""
        from ib_async import IB
        return IB.bracketOrder(self, *a, **k)

    def reqAllOpenOrders(self):
        return [t.order for t in self._trades]

    def reqOpenOrders(self):
        return self.reqAllOpenOrders()

    def reqAutoOpenOrders(self, *_):
        return None

    def openTrades(self):
        return [t for t in self._trades if t.orderStatus.status not in ("Cancelled", "Filled")]

    def openOrders(self):
        return [t.order for t in self.openTrades()]

    def trades(self):
        return list(self._trades)

    def fills(self):
        return []

    def executions(self):
        return []

    def placeOrder(self, contract, order):
        if not getattr(order, "orderId", 0):
            order.orderId = next(_ids)
        t = FakeTrade(contract, order, "Submitted" if order.transmit else "PendingSubmit")
        self._trades.append(t)
        _log({"event": "placeOrder", "symbol": contract.symbol,
              "exchange": getattr(contract, "exchange", None),
              "account_mode": "LIVE" if any(not a.startswith("DU") for a in self._accounts) else "PAPER",
              "action": order.action, "type": order.orderType, "qty": order.totalQuantity,
              "lmt": getattr(order, "lmtPrice", None), "aux": getattr(order, "auxPrice", None),
              "transmit": bool(order.transmit), "parentId": getattr(order, "parentId", 0),
              "oca": getattr(order, "ocaGroup", ""), "tif": getattr(order, "tif", ""),
              "outsideRth": getattr(order, "outsideRth", None), "orderId": order.orderId})
        return t

    def cancelOrder(self, order):
        for t in self._trades:
            if t.order is order or t.order.orderId == getattr(order, "orderId", None):
                t.orderStatus.status = "Cancelled"
        _log({"event": "cancelOrder", "orderId": getattr(order, "orderId", None)})
        return None


# ---------------------------------------------------------------------------
# fixture mode for yfinance (installed by lib.yahoo when TRADING_DATA=fixture)
# ---------------------------------------------------------------------------

_DAILY_ROWS = {"1d": 1, "2d": 2, "5d": 5, "1mo": 21, "3mo": 63, "6mo": 126,
               "1y": 252, "2y": 504, "5y": 1260, "max": 100000}
_INTRADAY = {"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h"}


def _cut(h, period, interval):
    """No look-ahead: drop bars after the frozen clock, then apply `period`."""
    from lib import clock
    if h.empty:
        return h
    now = clock.now_et()
    idx = h.index
    if idx.tz is None:
        idx = idx.tz_localize(clock.ET) if interval in _INTRADAY else idx.tz_localize(None)
    if interval in _INTRADAY:
        h = h[idx <= now]
        if period and period.endswith("d") and period[:-1].isdigit():
            days = sorted({i.date() for i in h.index})[-int(period[:-1]):]
            h = h[[i.date() in days for i in h.index]]
    else:
        h = h[[i.date() <= now.date() for i in h.index]]
        if interval == "1d" and h.index.size and h.index[-1].date() == now.date() \
                and now.time() < __import__("datetime").time(16, 0):
            h = h.iloc[:-1]                       # today's daily bar isn't complete yet
        h = h.tail(_DAILY_ROWS.get(period, len(h)))
    return h


class FixtureTicker:
    def __init__(self, symbol, *a, **k):
        self.ticker = symbol.upper()
        self.news = []

    def history(self, period="1mo", interval="1d", start=None, end=None, **_):
        h = fixture_history(self.ticker, interval)
        return _cut(h, period, interval)

    @property
    def fast_info(self):
        d = self.history("5d", "1d"); i = self.history("1d", "5m")
        last = float(i["Close"].iloc[-1]) if not i.empty else (float(d["Close"].iloc[-1]) if not d.empty else None)
        prev = float(d["Close"].iloc[-1]) if not d.empty else None
        vol = float(i["Volume"].sum()) if not i.empty else None
        avg = float(fixture_history(self.ticker, "1d")["Volume"].tail(63).mean()) if not d.empty else None
        return types.SimpleNamespace(last_price=last, previous_close=prev, last_volume=vol,
                                     three_month_average_volume=avg)

    @property
    def info(self):
        return {}


def _fixture_screen(query, *a, **k):
    name = query if isinstance(query, str) else "market_scan"
    if name == "market_scan":
        rows = fixture_screen("market_scan")
        quotes = [{"symbol": r["symbol"], "regularMarketPrice": r.get("price"),
                   "regularMarketChangePercent": r.get("pct_change"),
                   "regularMarketVolume": r.get("volume"),
                   "averageDailyVolume3Month": r.get("avg_vol_3m"), "marketCap": r.get("mktcap")}
                  for r in rows]
        return {"quotes": quotes}
    aliases = {"day_gainers": "gainers", "day_losers": "losers", "most_actives": "most_active",
               "most_shorted_stocks": "most_shorted"}
    return {"quotes": [{"symbol": s} for s in fixture_screen(aliases.get(name, name))]}


def _fixture_download(tickers, start=None, end=None, interval="1d", group_by="column", **_):
    syms = [tickers] if isinstance(tickers, str) else list(tickers)
    frames = {s: FixtureTicker(s).history("max" if interval == "1d" else "60d", interval) for s in syms}
    frames = {s: f for s, f in frames.items() if not f.empty}
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, axis=1)
    if start:
        out = out[[i.date() >= pd.Timestamp(start).date() for i in out.index]]
    return out


def install_fixture_data():
    """Point yfinance at the fixture dir (idempotent)."""
    import yfinance as yf
    if getattr(yf, "_trading_fixture", False):
        return
    yf.Ticker = FixtureTicker
    yf.screen = _fixture_screen
    yf.download = _fixture_download
    yf._trading_fixture = True
