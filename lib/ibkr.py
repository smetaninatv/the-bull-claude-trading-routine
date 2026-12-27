"""Interactive Brokers connection + order helpers (ib_async).

HUMAN-IN-THE-LOOP: orders are built with transmit=False. Nothing is sent to
IBKR until `transmit()` is called after the user approves.
"""
import math
import sys
import time

from ib_async import IB, LimitOrder, Stock, StopOrder

from lib.config import load_strategy

HOST = "127.0.0.1"
# This machine's Gateway API socket listens on 4001. Note: the port does NOT
# decide paper vs live — the login does. Paper accounts are DU..., live are U....
# Live is accepted only with `account.allow_live: true` in config/risk.yaml.
DEFAULT_PORT = 4001
CLIENT_ID = 17

# When orders may fill: config/strategy.yaml `orders.outside_rth` /
# `orders.overnight`. This Gateway's order preset is RTH-only, which parks
# pre-market entries until 9:30 (the MU case: a pre-market limit
# wouldn't fill until the flag was set), so outsideRth is set at construction.
# (User rules: "always use outsideRTH=True"; "let
# orders fill overnight as well".)
def _orders_cfg():
    return (load_strategy() or {}).get("orders", {}) or {}


OUTSIDE_RTH = bool(_orders_cfg().get("outside_rth", True))
OVERNIGHT = bool(_orders_cfg().get("overnight", True))
OVERNIGHT_EXCHANGE = _orders_cfg().get("overnight_exchange", "OVERNIGHT")


def _session_flags(o):
    """Apply the fill-hours settings to an order."""
    o.outsideRth = OUTSIDE_RTH
    # Newer IBKR APIs take an "include overnight" flag on SMART orders; set it
    # whenever the installed ib_async exposes the field.
    if OVERNIGHT and hasattr(o, "includeOvernight"):
        o.includeOvernight = True
    return o


def route_for_session(ib, contract, orders):
    """Contract to send `orders` on right now.

    During the overnight session (lib.hours) a SMART order does not trade, so
    when `orders.overnight` is on and every leg is a limit order, route to the
    overnight venue (`orders.overnight_exchange`). Stop legs can't trade
    overnight; such a group stays on SMART and works from the pre-market.
    """
    from lib import hours
    if not (OVERNIGHT and hours.session_at() == "overnight"):
        return contract
    if any(o.orderType != "LMT" for o in orders):
        print(f"[ibkr] overnight session: {contract.symbol} group has a stop leg, "
              "so it stays on SMART and starts working in the pre-market",
              file=sys.stderr)
        return contract
    if any(hasattr(o, "includeOvernight") for o in orders):
        return contract                     # SMART + includeOvernight covers it
    on = Stock(contract.symbol, OVERNIGHT_EXCHANGE, contract.currency or "USD")
    ib.qualifyContracts(on)
    print(f"[ibkr] overnight session: routing {contract.symbol} to "
          f"{OVERNIGHT_EXCHANGE}", file=sys.stderr)
    return on


def _live_allowed():
    """`account.allow_live` from config/risk.yaml (default False = paper only)."""
    from lib.config import load_risk
    return bool(load_risk().get("account", {}).get("allow_live", False))


def broker_available(host=HOST, port=DEFAULT_PORT, timeout=1.0):
    """True if something is listening on the IB Gateway API port.

    False in a cloud run (no Gateway there) or when Gateway is down; the
    routines then run in no-broker mode: research only, sized from
    `account.size_usd`, no orders. Cheap: one TCP connect, no IBKR session.
    """
    from lib import fakes
    if fakes.broker_is_fake():
        return True
    if fakes.eval_mode():
        return False                      # evals never see a real Gateway
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def live_accounts(ib):
    """Managed accounts that are LIVE (real money). Paper accounts start 'DU'."""
    return [a for a in ib.managedAccounts() if not a.startswith("DU")]


def is_live(ib):
    """True if this connection is to a live (real-money) account."""
    return bool(live_accounts(ib))


def account_mode(ib):
    """'LIVE' or 'PAPER' — use in every approval ask so the stakes are explicit."""
    return "LIVE" if is_live(ib) else "PAPER"


def connect(host=HOST, port=DEFAULT_PORT, client_id=CLIENT_ID, readonly=False,
            require_paper=None):
    """Connect to IB Gateway/TWS (paper or live — the Gateway login decides).

    SAFETY: live (U...) accounts are accepted only when `account.allow_live:
    true` in config/risk.yaml. `require_paper=True/False` overrides the config
    for this call. Every connection prints a PAPER / LIVE banner to stderr.
    """
    if require_paper is None:
        require_paper = not _live_allowed()
    from lib import fakes
    if fakes.eval_mode() and not fakes.broker_is_fake():
        raise RuntimeError("TRADING_EVAL is set: refusing a real broker connection "
                           "(evals use TRADING_BROKER=fake)")
    ib = fakes.FakeIB.from_state() if fakes.broker_is_fake() else IB()
    ib.connect(host, port, clientId=client_id, readonly=readonly)
    live = live_accounts(ib)
    if live and require_paper:
        ib.disconnect()
        raise RuntimeError(
            f"Refusing to proceed: connected to LIVE account(s) {live} but live "
            "trading is disabled. Log IB Gateway into the PAPER account (DU...), "
            "or set `account.allow_live: true` in config/risk.yaml."
        )
    if live:
        print(f"[ibkr] *** LIVE ACCOUNT {', '.join(live)} — REAL MONEY ***",
              file=sys.stderr)
    else:
        print(f"[ibkr] paper account {', '.join(ib.managedAccounts())}",
              file=sys.stderr)
    try:                                   # size positions off the real account
        from lib.config import save_account_equity
        nl = account_value(ib, "NetLiquidation")
        if nl and nl > 0:
            save_account_equity(nl, ",".join(ib.managedAccounts()))
    except Exception as e:                 # sizing falls back to account.size_usd
        print(f"[ibkr] account value not saved: {e!r}", file=sys.stderr)
    try:                                   # keep IBKR's session schedule cached
        from lib import hours
        hours.refresh_if_stale(ib)
    except Exception as e:                 # never block a connection on it
        print(f"[ibkr] hours refresh skipped: {e!r}", file=sys.stderr)
    _log_event("broker_connect", "ok", f"{'LIVE' if live else 'PAPER'} "
               f"{', '.join(_mask(a) for a in ib.managedAccounts())} client {client_id}")
    return ib


def _mask(account):
    """U21731714 -> U***714 (logs never carry the full account number)."""
    a = str(account)
    return a[:1] + "***" + a[-3:] if len(a) > 4 else a


def _log_event(name, status, detail, **extra):
    """Safety events: always recorded, even with no routine run open."""
    try:
        from lib import runlog
        runlog.event(name, status, detail, always=True, **extra)
    except Exception:
        pass


def _describe(o):
    px = getattr(o, "lmtPrice", None) if o.orderType == "LMT" else getattr(o, "auxPrice", None)
    return f"{o.action} {o.totalQuantity:g} {o.orderType} @ {px}"


def _usd_per_base(ib, base):
    """USD per 1 unit of the account's base currency (e.g. EURUSD ≈ 1.16).

    IBKR's `ExchangeRate` tag gives base-per-unit of each currency, so for
    currency 'USD' it is base-per-USD → invert. Falls back to Yahoo FX.
    """
    for v in ib.accountValues():
        if v.tag == "ExchangeRate" and v.currency == "USD":
            try:
                r = float(v.value)
                if r > 0:
                    return 1.0 / r
            except ValueError:
                pass
    try:
        import yfinance as yf
        px = yf.Ticker(f"{base}USD=X").history(period="5d")["Close"]
        if len(px):
            return float(px.iloc[-1])
    except Exception:
        pass
    return None


def account_value(ib, tag="NetLiquidation"):
    """Account value for `tag`, in **USD** (prices are USD).

    Live accounts may have a non-USD base currency (this one is EUR): when no
    USD figure is reported, the base-currency value is converted to USD.
    Returns None if the value (or the FX rate) is unavailable.
    """
    vals = [v for v in ib.accountValues() if v.tag == tag]
    for v in vals:
        if v.currency == "USD":
            return float(v.value)
    for v in vals:
        if v.currency not in ("BASE", "") and v.currency.isalpha() and len(v.currency) == 3:
            rate = _usd_per_base(ib, v.currency)
            return float(v.value) * rate if rate else None
    for v in vals:
        if v.currency == "BASE":
            return float(v.value)
    return None


def equity(ib):
    """Net liquidation value (account equity), or None if unavailable."""
    return account_value(ib, "NetLiquidation")


def day_trades_remaining(ib):
    """Day trades IBKR will still allow under the PDT rule.

    Returns an int, or None if not reported. IBKR uses a large/negative value
    (e.g. -1) to mean effectively unlimited (account >= $25k or not a margin
    account). For PDT-restricted accounts it counts down toward 0.
    """
    for v in ib.accountValues():
        if v.tag == "DayTradesRemaining":
            try:
                return int(float(v.value))
            except (TypeError, ValueError):
                return None
    return None


def positions(ib):
    return ib.positions()


def portfolio(ib):
    """Portfolio items: position size, market price, avg cost, unrealized P&L.

    Richer than positions() — use this for analysis and the no-exit-at-loss check
    (item.unrealizedPNL, item.averageCost, item.marketPrice).
    """
    return ib.portfolio()


def open_orders(ib, settle=1.0, retries=2):
    """All open orders as Trade objects (contract + order + orderStatus).

    Used to find the current resting stop/target orders so the exit scan can
    raise them (and to avoid double-sending).

    On this Gateway `ib.openTrades()` frequently comes back EMPTY if read
    immediately — `reqAllOpenOrders()` is async and the response needs a moment
    to populate over the event loop. A single empty read was falsely flagging
    every position UNPROTECTED. So: request, wait `settle` seconds,
    and retry up to `retries` times before trusting an empty result. A genuinely
    flat book still returns [] after the retries.
    """
    trades = []
    for _ in range(retries + 1):
        ib.reqAllOpenOrders()
        ib.sleep(settle)
        trades = list(ib.openTrades())
        if trades:
            return trades
    return trades


def qualify(ib, symbol, exchange="SMART", currency="USD"):
    c = Stock(symbol, exchange, currency)
    ib.qualifyContracts(c)
    return c


def prepare_entry(ib, symbol, action, quantity, entry, stop):
    """Entry limit + attached hard protective stop, NO fixed take-profit.

    Preferred over prepare_bracket for this strategy: the 2-bar TRAILING stop
    (managed by the exit scan) governs the upside, so a fixed target would only
    cap the winner. `stop` should be the catastrophic floor (see
    lib.config.catastrophic_stop). Both orders have transmit=False until approved.
    Returns (contract, [parent, protective_stop]).
    """
    contract = qualify(ib, symbol)
    action = action.upper()
    exit_action = "SELL" if action == "BUY" else "BUY"
    parent = LimitOrder(action, quantity, entry,
                        orderId=ib.client.getReqId(), transmit=False)
    protective = StopOrder(exit_action, quantity, stop,
                           orderId=ib.client.getReqId(),
                           parentId=parent.orderId, transmit=False)
    for o in (parent, protective):
        _session_flags(o)
    return contract, [parent, protective]


def prepare_bracket(ib, symbol, action, quantity, entry, stop, target):
    """Build a bracket (entry limit + stop-loss + take-profit) WITHOUT sending.

    Use only if you deliberately want a fixed take-profit (e.g. a partial
    scale-out). For the default trailing-stop strategy, prefer prepare_entry.
    Returns (contract, [parent, take_profit, stop_loss]). All have transmit=False.
    """
    contract = qualify(ib, symbol)
    bracket = ib.bracketOrder(
        action.upper(), quantity,
        limitPrice=entry, takeProfitPrice=target, stopLossPrice=stop,
    )
    for o in bracket:
        o.transmit = False
        _session_flags(o)
    return contract, list(bracket)


def scaled_split(quantity, partial_frac=0.5):
    """Split `quantity` into (partial, runner) shares for a scale-out.

    Both halves are >= 1 (a scale-out needs at least 2 shares). The partial is
    `floor(quantity * partial_frac)`, the runner gets the remainder.
    """
    if quantity < 2:
        raise ValueError(
            "scale-out needs quantity >= 2 (can't split 1 share); "
            "use prepare_entry / prepare_bracket instead"
        )
    q1 = max(1, math.floor(quantity * partial_frac))
    q2 = quantity - q1
    if q2 < 1:                       # partial_frac rounded up to the whole size
        q1, q2 = quantity - 1, 1
    return q1, q2


def prepare_scaled_bracket(ib, symbol, action, quantity, entry, stop,
                           target1=None, target2=None, partial_frac=0.5):
    """Scale-out entry: take a partial at target1 (default 1:1 R), run the rest.

    The professional exit: bank ~half at the first target, move risk off, and let
    the remainder run on the trailing stop (the exit scan's 2-bar ratchet). Built
    as TWO independent OCA sub-brackets so a partial fill does NOT strand the runner:

        parent  : <action> quantity @ entry            (limit, transmit=False)
        partial : <exit> q1 @ target1  +  <exit> q1 STP stop   (OCA group ...-P)
        runner  : [<exit> q2 @ target2]  +  <exit> q2 STP stop (OCA group ...-R)

    - When target1 fills, only the PARTIAL's stop cancels (its own OCA); the runner
      keeps its own stop, which the exit scan then ratchets up. The two halves never
      interfere.
    - `target1=None` defaults to **1:1 reward:risk** (`entry +/- |entry-stop|`) — the
      standard "first scale at 1R".
    - `target2=None` (default) gives the runner **no fixed target** — the trailing
      2-bar stop runs it (house style). Pass a price to cap the runner instead.
    - Sizing: pass the full `quantity` from `config.position_size`; it's split here.
      Needs quantity >= 2.

    All legs are transmit=False. Returns (contract, [parent, ...legs]); release with
    `transmit()` (sets the last leg transmit=True) after the user approves.
    """
    action = action.upper()
    exit_action = "SELL" if action == "BUY" else "BUY"
    sign = 1 if action == "BUY" else -1
    risk = abs(entry - stop)
    if target1 is None:
        target1 = round(entry + sign * risk, 2)          # 1:1 R

    q1, q2 = scaled_split(quantity, partial_frac)
    contract = qualify(ib, symbol)
    rid = ib.client.getReqId
    parent = LimitOrder(action, quantity, entry, orderId=rid(), transmit=False)
    base = f"{symbol}_SCALE_{parent.orderId}"
    legs = [parent]

    # Partial sub-bracket (OCO: target1 vs stop), size q1
    ocp = f"{base}_P"
    legs.append(LimitOrder(exit_action, q1, target1, orderId=rid(),
                           parentId=parent.orderId, ocaGroup=ocp, ocaType=1,
                           transmit=False))
    legs.append(StopOrder(exit_action, q1, stop, orderId=rid(),
                          parentId=parent.orderId, ocaGroup=ocp, ocaType=1,
                          transmit=False))

    # Runner sub-bracket, size q2. With a fixed target -> its own OCO; without ->
    # a lone protective stop (the exit scan trails it). Only OCA-link when paired.
    if target2 is not None:
        ocr = f"{base}_R"
        legs.append(LimitOrder(exit_action, q2, target2, orderId=rid(),
                               parentId=parent.orderId, ocaGroup=ocr, ocaType=1,
                               transmit=False))
        legs.append(StopOrder(exit_action, q2, stop, orderId=rid(),
                              parentId=parent.orderId, ocaGroup=ocr, ocaType=1,
                              transmit=False))
    else:
        legs.append(StopOrder(exit_action, q2, stop, orderId=rid(),
                              parentId=parent.orderId, transmit=False))
    for o in legs:
        _session_flags(o)
    return contract, legs


def should_profit_lock(avg_cost, last, atr, min_gain_atr=0.5):
    """Is the gain big enough that a profit-lock stop would have ROOM to breathe?

    Guard for the in-profit auto-lock. A position only marginally above cost
    produces a lock stop pinned within a tick of market (profit_lock_stop clamps
    to `last - tick`), which then fires on ANY downtick — converting a live swing
    into an instant breakeven exit and destroying the thesis. BABA:
    +$3.35 open gain would have set a stop $0.01 under market.

    So require the open gain to be at least `min_gain_atr` x ATR before locking.
    Below that the position is "marginally green" = noise, not an earned gain:
    leave existing protection alone and wait. Returns True when locking is safe.
    """
    if last <= avg_cost:
        return False
    if not atr or atr <= 0:
        return False
    return (last - avg_cost) >= min_gain_atr * float(atr)


def profit_lock_stop(avg_cost, last, ratchet, tick=0.01):
    """Stop level for locking in a gain on an in-profit LONG (never below cost).

    Given the position's average cost, current price, and the raw 2-bar ratchet
    level, return a stop that is guaranteed to be a DE-RISKING profit/breakeven
    lock: at least `avg_cost` (so a fill can't realize a loss), at most one tick
    below `last` (so it doesn't fire instantly), and equal to the ratchet when
    the ratchet sits inside that band (locking as much of the gain as structure
    allows). Only meaningful when `last > avg_cost` (the caller's "in profit"
    gate). Returns the rounded stop price — or **None when the ratchet is at or
    above the market**: the trailing stop has already been hit, so a "lock" would
    sit a tick under the price and sell on the next downtick — an exit that
    skipped approval (agent eval, Dec 27). The caller must then propose the exit
    for approval (user rule) instead of locking.
    """
    if ratchet is not None and float(ratchet) >= float(last):
        return None
    upper = round(last - tick, 2)                 # just under market
    lock = max(avg_cost, min(ratchet, upper))     # never below cost, never >= market
    return round(lock, 2)


def ratchet_lock_oca(ib, symbol, quantity, stop, target, replace_trades=(),
                     exit_action="SELL", tag="ratchetlock", avg_cost=None, last=None):
    """De-risk a PROFITABLE open position: rest a ratchet-stop + chart-target OCA pair.

    For a position now trading above its average cost, replace any loose
    stop/target with a single OCA pair where a fill on either leg cancels the
    other:
        <exit> quantity STP  @ stop    (profit-lock / ratchet stop, >= avg cost)
        <exit> quantity LMT  @ target  (chart-resistance target, from lib.indicators.chart_target)
    Both GTC, same ocaGroup, ocaType=1. Because the stop sits at/above average
    cost this only LOCKS IN A GAIN (de-risking), so — like a stop-raise — it is
    transmitted immediately, no approval (user rule).

    `replace_trades` = existing open Trade objects for this symbol to cancel first
    (the loose stop/target being superseded). Uses DIRECT GTC placement (not the
    transmit() helper, which sets outsideRth and trips Error 10349 -> TIF DAY on
    this Gateway). Returns [stop_trade, target_trade].

    SAFETY: this is the one path that sends orders without approval, so pass
    `avg_cost` (and `last`): it raises instead of placing a stop below cost
    (no_exit_at_loss) or at/above the market (would fill at once).
    """
    if stop is None:
        raise ValueError("ratchet_lock_oca: no lock stop — the trailing stop is already hit; "
                         "propose the exit for approval instead")
    if avg_cost is not None and stop < float(avg_cost):
        raise ValueError(f"ratchet_lock_oca: stop {stop} is below avg cost {avg_cost} "
                         "— not a de-risking lock; needs approval")
    if last is not None and stop >= float(last):
        raise ValueError(f"ratchet_lock_oca: stop {stop} is at/above the market {last}")
    if target is not None and stop >= target:
        raise ValueError(f"ratchet_lock_oca: stop {stop} must be below target {target}")
    for t in replace_trades:
        try:
            ib.cancelOrder(t.order)
        except Exception:
            pass
    if replace_trades:
        ib.sleep(0.5)
    contract = qualify(ib, symbol)
    group = f"{symbol}_{tag}_{int(time.time())}"
    rid = ib.client.getReqId
    # OCA SIBLINGS (no parent chain): both legs must be transmit=True. A held
    # (transmit=False) leg is never released by a sibling's transmit=True — it
    # would sit in PendingSubmit and then drop, leaving the position half-covered
    # (BABA: the stop vanished, only the target rested). The ocaGroup
    # links them so a fill on one still cancels the other.
    stop_o = StopOrder(exit_action, quantity, stop, orderId=rid(),
                       tif="GTC", ocaGroup=group, ocaType=1, transmit=True)
    tgt_o = LimitOrder(exit_action, quantity, target, orderId=rid(),
                       tif="GTC", ocaGroup=group, ocaType=1, transmit=True)
    trades = [ib.placeOrder(contract, stop_o), ib.placeOrder(contract, tgt_o)]
    _log_event("auto_profit_lock", "ok", f"{symbol}: {_describe(stop_o)} + {_describe(tgt_o)} (OCA, no approval: de-risking)",
               symbol=symbol, stop=stop, target=target, avg_cost=avg_cost)
    return trades


def transmit(ib, contract, bracket):
    """Send a previously-prepared bracket AFTER the user approves it.

    Placing the last child with transmit=True releases the whole group. Works for
    prepare_entry / prepare_bracket / prepare_scaled_bracket (the parent is first
    and the final leg's transmit=True releases every order in the group).
    """
    for o in bracket:
        _session_flags(o)
    bracket[-1].transmit = True
    contract = route_for_session(ib, contract, bracket)
    print(f"[ibkr] transmitting {len(bracket)} order(s) for {contract.symbol} "
          f"to {account_mode(ib)} account ({contract.exchange})", file=sys.stderr)
    trades = [ib.placeOrder(contract, o) for o in bracket]
    _log_event("order_transmit", "ok", f"{account_mode(ib)} {contract.symbol}: "
               + "; ".join(_describe(o) for o in bracket),
               symbol=contract.symbol, account_mode=account_mode(ib), legs=len(bracket))
    return trades
