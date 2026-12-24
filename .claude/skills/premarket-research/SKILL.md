---
name: premarket-research
description: Pre-market research (~13:30 CET / 7:30 ET, Mon-Fri). Screens the live market (dynamic universe + holdings) for day, swing and dip-reversion candidates, computes indicators, reads overnight news, and produces a ranked candidate list with charts, proposed entry/stop/target, and risk-checked sizing. Then, for any strong-fit day-trade candidates (zero, one, or several that meet all criteria), prepares ready-to-send orders showing capital deployed vs available and projected profit-at-target / loss-at-stop, and can place them on explicit approval (human-in-the-loop — never auto-transmitted; swings stay research-only).
---

# Pre-market research routine

Goal: hand the user a ranked, decision-ready shortlist of day- and swing-trade candidates with charts and reasoning, before the US open.

> **MANDATORY for every stock you name (user rule):** any ticker you *suggest, surface, or mention as a candidate* — day OR swing — MUST be presented with **(1) a potential ENTRY price, (2) an EXIT pair = STOP + TARGET, (3) the R:R, and (4) a saved annotated CHART** (`lib.charts.save_chart` with entry/stop/target). Never list a ticker as a candidate without these four. If a name is too extended for a clean entry (R:R poor / at highs), still show the levels but say so plainly and label it "day-trade only / watch" — don't drop the prices. A bare ticker is not an acceptable suggestion.

> **No broker? (cloud run, or Gateway down)** — if `lib.ibkr.broker_available()` is False, follow **[docs/CLOUD.md](../../../docs/CLOUD.md)**: in a scheduled cloud run check `lib.desk.cloud_window("premarket-research")` first and stop silently if it's closed; skip every IBKR step (connect, holdings, account values, order building), use `lib.screener.yahoo_bars` for daily bars, size from `account.size_usd`, turn each step-9 order into an action item, write the report to `lib.desk.report_path(...)` and email it as CLOUD.md says. Everything else runs as below.

## Run log (every run)

Record this run's steps and results with `lib.runlog` (see its docstring):
- First: `.venv/bin/python -m lib.runlog start premarket-research` (`--mode cloud` in a cloud run).
- After each numbered step: `.venv/bin/python -m lib.runlog step "<step no. + name>" ok|warn|error|skip "<one-line result>"` —
  `warn` for degraded data, `skip` for a step that didn't apply, `error` for a step that failed.
- **Before every `lib.ibkr.transmit(...)`:** log the approval, e.g. `step "approval" ok "user approved CARG 189 @ 33.01 (LIVE)"`. An order sent with no approval step is flagged critical by the weekly analysis. Automatic de-risking (stop raise, profit lock) needs no approval step: the code logs it.
- Last: `.venv/bin/python -m lib.runlog end ok|error "<the headline result>"`.
- Broker connections, orders, the profit lock and data problems are logged by the code itself.
- Cloud runs attach the log (`.venv/bin/python -m lib.runlog path`) to their email as `runlog.jsonl`.

## Steps

0. **Market-closed guard — check FIRST, before anything else.** Covers **weekends AND holidays** with the same explicit notice (never run silently / never present stale data as live).
   ```python
   from lib.realtime import market_closed_reason, next_trading_day
   reason = market_closed_reason()      # None when a real session is live
   if reason:
       print(f"MARKET CLOSED — {reason}. Next session: {next_trading_day():%a %b %d}.")
   ```
   If `market_closed_reason()` returns a reason (a holiday like *Juneteenth*, or a weekend like *Saturday*, or weekday off-hours), the US market is **closed** — **STOP the routine** and tell the user plainly: "🛑 **Market closed — *<reason>*; next session *<date>*.**" Do **NOT** run the scan, tape read, or candidate analysis: `day_trade_conditions()` returns score 0, and any yfinance "movers"/prices are **stale carry-over** that will mislead. Only continue when `market_closed_reason()` is `None` (a real pre/open session). This applies to manual runs and scheduled auto-runs alike — say it's closed, don't skip silently.

   **Also check the clock:** if `lib.realtime.is_early_close()` returns a value (read from IBKR's published schedule, e.g. "closes 13:00 ET"), say so at the top of the report and keep day trades small or skip them (short, thin session). If `market_session()` is `"overnight"`, the guard lets the routine run, but research is meant for ~7:30 ET: run that early only if the user asks, and label prices as overnight/indicative.

1. **Connect & set delayed data.**
   ```python
   from lib.ibkr import connect
   from lib.data import set_delayed
   ib = connect(); set_delayed(ib)
   ```

1b. **Day trade viability check.** Run this before building the full candidate universe so you can skip day-trade analysis on bad days:
   ```python
   from lib.realtime import day_trade_conditions, premarket_movers, webull_configured
   dt = day_trade_conditions()
   print(f"Day trade score: {dt['score']}/10 — {dt['verdict']}")
   for note in dt['notes']:
       print(f"  {note}")
   ```
   - **Score < 5:** Skip day trade candidates entirely. Note the reason (VIX too high / bearish tape). Proceed with swing research only.
   - **Score >= 5:** Continue with day trade analysis.
   - **Pre-market movers:** call `premarket_movers(top_n=10)` and add any high-volume gapper symbols to the candidate universe (Webull if configured, else yfinance). These are the best day trade setups — fresh catalysts.
   - **Webull status:** `webull_configured()` returns True if `config/webull_creds.json` exists. Note in the report whether pre-market data came from Webull or yfinance fallback.

1c. **ALWAYS print the ranked day-trade scan board with drivers + pros/cons** (when score >= 5). Run `lib.daytrade.scan()` then `annotate()` — this is a required output every premarket run, not optional. `annotate()` attaches each top name's **driver headline** (the news/catalyst) and **objective, rule-derived pros/cons**:
   ```python
   from lib.daytrade import scan, annotate
   from lib.screener import market_scan
   movers = [m["sym"] for m in premarket_movers(top_n=12)]
   active = [r["symbol"] for r in market_scan(min_relvol=0, size=30)]   # live, no hardcoded list
   board = annotate(scan(list(dict.fromkeys(movers + active))), top_n=10)  # ranked + driver + pros/cons
   for r in board[:10]:
       d = r.get("driver")
       drv = f"[{d['date']}] {d['title']}" if d else "(no recent headline)"
       print(f"{r['sym']:6} score={r['score']:2} RVOL={r['rvol']} dATR%={r['atr_pct']} gap={r['gap_pct']:+.1f} >VWAP={r['above_vwap']} ORB={r['orb_breakout']}")
       print(f"   DRIVER: {drv}")
       print(f"   PROS: {'; '.join(r.get('pros', [])) or '-'}")
       print(f"   CONS: {'; '.join(r.get('cons', [])) or '-'}")
   ```
   Render as the **Day-trade scan board** in the report (see step 8), with a **Driver** column and **Pros / Cons**. The driver is decisive context: it exposes when a gap is on a *dubious* catalyst (a "could rally 89%" pump, an analyst favoring a competitor, or **high RVOL with NO news = pump risk**) vs. a real one. Lead the shortlist with high-score names whose driver is legit AND that pass the entry gates. **Caveat:** premarket (before 9:30 ET) RVOL/gap/ATR%/RS/driver are meaningful but VWAP/ORB aren't formed yet — note that, and re-run `scan()+annotate()` in market-open for the live board.

1d. **ALWAYS print the dip-reversion board too — our actual edge.** The day/swing boards above hunt *momentum* (names going up now); but our realized winners (CCL +797, COIN +233, NBIS +100, BABA +40, OKTA +39, the RDDT/UBER recovery) came from buying names that **dropped hard then reverted UP**. `entry_quality` structurally rejects those (a big drop is NOT_STAGE2), so this board is required every run to surface them:
   ```python
   from lib.screener import oversold_reversion
   from lib.ibkr import portfolio  # fold our own underwater holds in as candidates
   holds = [p.contract.symbol for p in portfolio(ib)]
   # knife_gate_200=False = our style (recoveries from BELOW the 200 SMA, like RDDT);
   # set True for a stricter above-200-only list. include_wait=True adds a watchlist.
   from lib.config import stop_plan
   from lib.realtime import day_trade_conditions
   tape = day_trade_conditions()["score"]          # weak tape blocks cheap below-200 dips
   dip = oversold_reversion(extra=holds, per=30, knife_gate_200=False, include_wait=False,
                            tape_score=tape)
   for r in dip[:10]:
       sp = stop_plan(r["ideal_entry"], atr=r["atr"])   # catastrophic stop, ATR-aware
       print(f"{r['sym']:6} {r['label']} off-high={r['off_high_pct']}% RSI={r['rsi']} "
             f"a200={r['above_200']} entry={r['ideal_entry']} swing-stop={r['stop']} "
             f"cat-stop={sp['stop']} ({sp['pct']}%, ok={sp['ok']}) tgt={r['target']} RR={r['rr']}")
   ```
   Render as the **Dip-reversion board** in the report: `symbol | off-high% | RSI | above-200? | entry | stop | target | R:R | reason`. Each is a mean-reversion long: it dropped (off-high% / ATRs below the 20 SMA), the decline is **stabilizing** (RSI leaving oversold or a higher-low reversal bar — NOT still carving fresh 20-day lows, which labels FALLING_KNIFE and is excluded), entry on the reversal bar, stop under the swing low, target = the mean it fell from. **Apply judgment:** `a200=False` names are deeper-value/higher-beta (our edge, but riskier — many are small-cap crypto/quantum/solar names on this board); prefer liquid, quality names and a real or improving catalyst. These are TP-only-friendly (defined reversion target). **Recommend at most `dip.max_per_day` dip trades** (best R:R first); skip any whose `stop_plan(...)["ok"]` is False. This board complements — does not replace — the momentum boards; a name can be a legit buy from either.

2. **Build the candidate universe — FULLY DYNAMIC, no hardcoded watchlist.** The universe is searched live every run:
   ```python
   holdings = [p.contract.symbol for p in lib.ibkr.portfolio(ib)]
   universe = lib.screener.dynamic_universe(min_relvol=0, extra=holdings + lib.config.load_watchlist())
   ```
   `dynamic_universe()` unions, every call: (a) the **full-market relative-volume scan** (`market_scan`, TradingView-style: Price>$5, Mkt cap>$2B, Vol>1M, %change>3), (b) the **Yahoo Finance discovery screens** (gainers / most_active / growth_tech), and (c) the **near-real-time pre-market movers** (`premarket_movers`, Webull/yfinance). `extra=` folds in **current holdings** (always researched — tag held names so analysis covers managing the position, not just a fresh entry) plus any **optional user pins** in `config/watchlist.txt` (empty by default; there is NO hardcoded core list). **Pass `min_relvol=0` pre-market** — cumulative relvol under-reports before 9:30 ET; lean on %change/gap pre-open, re-apply relvol>2 at market-open. The IBKR scanner (`lib.data.scan`) tends to time out on this Gateway — skip gracefully.
   - **Inspect the rich `market_scan` rows directly** (not just symbols) when you want the relvol/%change/mktcap to rank by: `rows = lib.screener.market_scan(min_relvol=0, size=50)` returns `{symbol, price, pct_change, volume, avg_vol_3m, relvol, mktcap}` per name. Surface the top relvol/%change names that also clear the swing or day rules — this is the TradingView "Rel vol > 2" board, built in-house.
   - **Watch for degraded discovery.** `dynamic_universe()`/`discover()` print `[screener] WARN: ...` to stderr if the scan/screens/movers returned 0 (API hiccup or feed down). If you see these, the universe has quietly shrunk to **holdings (+ any pins) only**. **State this explicitly at the top of the report** ("⚠ live market discovery unavailable this run — holdings only") so a thin candidate list isn't mistaken for a quiet market. Don't silently proceed as if you scanned the whole market.
3. **Pull data + indicators** for each candidate.
   - **Swing:** daily bars via `lib.data.historical_bars(ib, sym, "1 Y", "1 day")` (or `lib.screener.yahoo_bars` as fallback) then `lib.indicators.add_indicators(df)`.
   - **Day trade:** use `lib.realtime.get_intraday_bars(sym, "5m")` — this is near-real-time (Webull if configured, else yfinance), replacing the 15-min delayed IBKR feed. Then `lib.indicators.add_vwap(df)`. Do **not** use `lib.data.intraday_bars()` for day trade decisions — it is delayed.
   - Load thresholds via `lib.config.load_strategy()`.
4. **Apply the user's rule shortlist (hybrid).** These are the user's rules — apply them, don't substitute generic ones. Tag each candidate `day` or `swing`.

   **Swing (daily chart):**
   - **⭐ ENTRY-TIMING GATE — `lib.indicators.entry_quality(df)` (the "good moment to buy" check).** This is how the consistent winners (Weinstein/Minervini/O'Neil) actually buy: a Stage 2 uptrend bought at a *low-risk* moment, **never extended.** Run it on every swing candidate and let it drive the recommendation:
     - **`BUYABLE_PULLBACK` / `BUYABLE_BASE`** → this is an actionable buy NOW. Use `ideal_entry` (just above the rising 20 SMA / the pivot) as the entry — the stop sits right below it, so risk is tight and R:R is high.
     - **`EXTENDED`** → the name has already run (the ALAB/COIN/SMCI-at-highs trap we kept falling into). **Do NOT suggest buying it.** Show it on a *watchlist* with "wait for a pullback to ~`ideal_entry`", not as a buy.
     - **`MID_TREND`** → in an uptrend but mid-range (no pullback, no tight base) → also "wait for the pullback to `ideal_entry` or a tight pivot." (PTCT was MID_TREND with ideal_entry $75.50 — we chased it at $84.43; this gate would have said wait.)
     - **`NOT_STAGE2`** → below a rising 50/200 SMA → **skip entirely**, no trend behind it (COIN/SMCI were NOT_STAGE2 — buys we should never have made).
     **Rule: only names that come back `buyable=True` go on the actionable swing shortlist; everything else is watch-only with its pullback level.** This replaces "it's trending + broke out → buy" (which surfaced extended chases) with "it's Stage 2 AND it's a low-risk moment → buy."
   - **Macro trend filter — 200 SMA:** only go long when price is above `sma200` (uptrend). Skip / treat as short-bias if below. (Subsumed by `entry_quality`'s Stage 2 check, which is stricter — it also requires a *rising* 50 SMA.)
   - **Momentum/entry — 8 EMA:** favour names where price is holding above a rising `ema8`, or pulling back to the `ema8` and resuming — that's the entry trigger inside the larger 200 SMA trend.
   - **Resistance breakout:** use `lib.indicators.find_resistance(df, lookback, tolerance_pct, min_touches)` then `lib.indicators.is_breakout(df, level, confirm_pct)`. `find_resistance` returns the **nearest** tested level within `max_dist_pct` of price. A `None` result is legitimate: a name in price discovery / clean uptrend has **no horizontal 2-touch ceiling** — don't force a breakout read, fall back to the 200 SMA + 8 EMA momentum rule. A fresh breakout (`is_breakout` True) of a real nearby level, while above the 200 SMA with 8 EMA momentum, is the strongest swing setup. Note the level and touch count in the rationale.

   **Day (5-min chart):**
   - **VWAP:** long bias when price is above session `vwap`; entries on a reclaim/hold of VWAP. Avoid longs trading below VWAP.
   - **Dollar-volume floor:** require `lib.indicators.dollar_volume_ok(df, min_dv=day.min_dollar_volume)` (3-bar avg) — dollar volume, because share counts mean different things for a $12 vs a $500 stock.
   - **Entry ZONE, not a single price.** Give a band (e.g. "$101.50–$102.20, VWAP reclaim/8-EMA pullback"), so a fast move within it still qualifies rather than missing on a 30¢ tick (CRWV lesson). Note the lowest realistic fill at the bottom of the zone.
   - **Target from intraday levels, NOT round analyst numbers.** Use prior-day high, premarket high, or a measured move off the opening range — these are where price actually reacts. AMD's $524 target was an analyst figure; the day topped at $521.69. On a trend day (`day_trade_conditions()["score"] >= 8`) note "no fixed target — trail" rather than a price.
   - **ATR noise band.** Compute `lib.indicators.noise_band(df, mult=1.5)` and surface it so we know up front how much room a stop needs. A stop tighter than the band will be shaken out by normal wiggle.
   - **Re-entry plan.** For each day candidate add a one-line re-entry note: "if stopped but still above VWAP on a trend day, re-enter on the VWAP reclaim." This pre-authorizes the exit-scan's post-stop re-entry scan.
   - **Scalp watch.** The five scalps (`lib.scalps`) are **intraday** patterns that can't fully form pre-open, but flag each day candidate with the scalp profile it's set up for so `/market-open` knows what to watch: a name **extended 3+ ATR below the open on RVOL>5** → *rubber_band* watch; a name that **drove off a higher-TF level and is basing** → *hitchhiker*; a name **below VWAP that's carving higher-lows** → *back$ide*; a name **reclaiming a broken level** → *second_chance*. Note the level (`lib.indicators.level_ladder`) each would trigger against. The actual detect/entry happens at the open on 1-min bars via `lib.scalps.detect_all`.
   - **Rank with `lib.daytrade.scan([...])`.** Scores each name 0-10 on **RVOL** (relative volume — the #1 day-trade selection metric), **daily ATR%** (juice, ~2-8%), **above-VWAP**, **Opening-Range Breakout**, **relative strength vs SPY**, and **gap%**. Premarket, RVOL/gap/ATR%/RS are meaningful; VWAP/ORB only firm up after the open (re-rank in market-open). Lead the day shortlist with the highest-RVOL leaders, not just the biggest gappers — RVOL tells you where the volume (and follow-through) actually is.
5. **Add judgment — CATALYST IS MANDATORY per shortlisted name (day AND swing).** For **every** name you will present (not just the day board), find its driver and show it:
   - **Web search first** for overnight/pre-market news on each shortlisted symbol — this is the real read (earnings, contract/deal, guidance, upgrade, sector move). Note catalysts, earnings dates, or red flags; down-rank anything with event risk that conflicts with the setup.
   - **Fallback / cross-check:** `lib.daytrade.latest_headline(sym)` returns the newest headline within 5 days (`{title, date, provider}`) or `None`. Use it when a web search is thin, and to timestamp the driver.
   - **Show it or say `—`.** Put the catalyst (headline/deal + date, or a 2–4 word tag) in the **Catalyst** column of BOTH tables below. If there is genuinely **no recent news**, write `—` — do **not** invent a catalyst or reuse a stale/generic article. "No catalyst" is itself information (a pure-technical setup, or on a high-RVOL mover a **pump-risk** flag). Never claim "catalyst-driven" without a per-name driver to back it.
5b. **Social sentiment overlay (contextual, never a trigger).** For the **shortlisted** names only (not the whole universe — keeps API calls light), call `lib.sentiment.social_snapshot(shortlist)`. It returns, per symbol: Reddit/WSB `mentions`/`rank`/24h deltas (ApeWisdom), StockTwits `bull_pct`/`messages`, a finance-VADER `news_score`, and a short `label`. Use it as a **tiebreaker and risk flag**, not a buy signal:
   - A `[!] crowded/late` flag (high WSB rank or a big mention spike **with** ≥70% bull) means the name is *already crowded* — treat as a caution on chasing, especially for a fresh breakout entry. Tighten or wait for a pullback rather than buying euphoria.
   - A `[!] neg catalyst` flag (news_score ≤ −0.3) is a red flag — reconcile with the setup before recommending.
   - Rising mentions + improving bull% on a name that *also* passes the technical rules is a mild confirmation. Sentiment alone never promotes a name onto the shortlist.
   - Degrades gracefully: if a source is down it returns blanks (`—`); do not block the routine on it.
6. **Propose levels & size.** For each pick set entry (a **zone** for day trades), stop (consider `lib.indicators.atr_stop`; for day trades the stop must clear `lib.indicators.noise_band(df, 1.5)`), target (intraday levels for day trades; "trail, no fixed target" on a trend day); size with `lib.config.position_size(entry, stop, style)`. **Verify `shares > 0` and `R:R` are real before presenting** — a past run showed every candidate with `qty=0 R:R=0.0x` because sizing silently failed; never present a plan with zero/blank sizing, debug it instead. Respect `limits` in `risk.yaml` (max positions, daily loss state).
7. **Charts + journal.** For each pick: `lib.charts.save_chart(df, sym, date_str, entry=, stop=, target=)` and `lib.journal.append_note(...)` with the rule trigger + your reasoning + chart path. Use today's date string for `date_str`.
8. **Report** to the user. The tables are research only; step 9 may add placeable orders for strong-fit day trades (zero, one or several), sent **only on explicit approval**. Lead with the scan board, then the two detail tables.

   **Day-trade scan board** (from step 1c, when score >= 5; always include it): `symbol | score (0-10) | RVOL | daily ATR% | gap% | >VWAP | ORB | RS vs SPY | Driver (news headline + date) | Pros | Cons`, sorted best-first, top ~10 names. This is the "where's the action today AND why" board — the day shortlist comes off the top of it, but the **Driver** column is a veto: a high score on a pump/dubious-catalyst name (e.g. high RVOL + no news) is a pass, not a buy.

   **Pre-market snapshot** (this exact format; timestamp in US/Eastern, ET; rows below are illustrative):

   ```
   PRE-MARKET DATA (as of HH:MM AM ET):
   Symbol | Price    | Change | Volume      | Key Levels        | Suggested Buy              | Catalyst                         | Social
   TSLA   | $245.30  | +2.1%  | High volume | R: $248, S: $242  | $242.50 (pullback to 8 EMA) | [07-10] Robotaxi Miami launch    | WSB #9, 64% bull, news mixed
   NVDA   | $892.50  | +3.8%  | Very high   | R: $900, S: $885  | $885.50 (breakout retest)   | —                                | WSB #5, 81% bull ⚠ crowded/late
   ```
   - **Price/Change** = last pre-market vs prior close. **Volume** = qualitative (Low/Average/High/Very high) vs the name's norm.
   - **Key Levels** = nearest Resistance (use `find_resistance`) and Support.
   - **Suggested Buy** = the proposed entry price + a 2–3 word reason (e.g. "breakout > R", "pullback to 8 EMA", "VWAP reclaim").
   - **Catalyst** = the per-name driver from step 5 (web search + `latest_headline`): a short headline/deal tag + date, or `—` if no recent news. **Required for every row** (day and swing) — never blank it silently.
   - **Social** = the `label` from `lib.sentiment.social_snapshot` (step 5b); render the `[!]` flag as ⚠. Show `—` if no signal. Sentiment is context, not a recommendation.

   **Trade plan** (the actionable risk detail): `symbol | style | entry | stop | target | shares | risk$ | catalyst | thesis (1 line) | chart path`. The **catalyst** column carries the same per-name driver (headline+date or `—`) so the actionable table never hides why the name is in play.

9. **Strong-fit day-trade orders — prepare ready order(s), show the money, place only on your OK (user rules).** After the report, prepare ready-to-send orders for the day-trade candidates that are a **strong fit**, each with the capital + P&L math, and place them **only on explicit approval** (never auto-transmitted; CLAUDE.md's autonomy rule for opening trades is unchanged).
   - **Additive, never a filter:** the full step-8 report is unchanged — **every** day and swing candidate stays listed in the scan board and both research tables. This step only *adds* placeable orders on top; it never trims the research tables.
   - **Offer ONLY strong fits — quality over a count.** A name qualifies only if it clears **every** day gate with conviction: `day_trade_conditions()["score"] >= 5`, high **RVOL**, ATR% in the juice range, above VWAP (where formed) / clean pre-open level, a **legit driver (not a high-RVOL-no-news pump)**, and **R:R >= 2**. **It can be zero, one, or several** — never force a pick. If nothing qualifies, say "**no strong-fit day trade today — placing nothing**" and stop. **Swings stay research-only** here (act on them in `/market-open`).
   - **Overnight session (when IBKR's schedule has one):** the stock has traded since the previous evening. Treat the **overnight + pre-market range** as the pre-open range: its high/low are the pre-market levels below. yfinance `prepost` bars only cover 04:00–20:00, so the overnight part is missing from them; read it from IBKR bars with `useRTH=False` when it matters, and say which range you used. Gap % stays measured against the prior **regular** close.
   - **Levels (pre-open caveat):** VWAP/ORB aren't formed before 9:30 ET, so build the entry from **pre-market levels** — a limit at the premarket-high breakout / prior-day-high reclaim (buy the level, don't chase; entry ≤ lowest realistic fill). Protective stop = `lib.config.catastrophic_stop(entry)`, widened to clear `lib.indicators.noise_band(df, 1.5)`. Target from intraday levels (prior-day / premarket high or measured move); on a trend day use a 2R estimate labelled "trail — est."
   - **Show the money — pull available capital and offer two sizes.** `avail = lib.ibkr.account_value(ib, "AvailableFunds")`, `bp = lib.ibkr.account_value(ib, "BuyingPower")`. For each strong-fit pick present BOTH:
     - **Risk-capped (default):** `qty = lib.config.position_size(entry, stop, "day")` — honors `risk.yaml` (`day_trading.risk_per_trade_pct` / `max_position_pct`).
     - **Conviction / all-in:** `qty_max = floor(min(avail, bp) / entry)` — the most the account can fund (respect PDT + a single-name sanity check). The user has said they'll size up on a great setup, so **offer it**, but make the downside explicit.
   - **For each pick AND each size, show in the ask:** `shares | 💵 $ deployed (shares×entry) | % of available | entry | stop | target | R:R | 💰 profit if target hit ($ = shares×(target−entry) and %) | 🔻 loss if stopped ($ = shares×(entry−stop) and %)`. **Always show the loss figure — it is the real check on going all-in.** Verify `shares > 0` and R:R are real; enforce PDT + daily-loss limits.
   - **Build un-transmitted at the chosen size:** `contract, orders = lib.ibkr.prepare_entry(ib, sym, "BUY", qty, entry, stop)` (both `transmit=False`). Orders rest as pre-open limits that fill at/after the open; **`/market-open` step 1c re-validates them against live VWAP** and can cancel/re-adjust if the open invalidates the setup.
   - **Ask per pick:** "place <SYM>? which size — **risk-capped** (N sh / $X, risks $L) or **all-in** (M sh / $Y, risks $L2)? (yes+size / no)". **Transmit only on explicit approval:** `lib.ibkr.transmit(ib, contract, orders)`; log `status="approved"` via `lib.journal.log_trade(...)`. On "no"/silence, leave it un-placed. **Never transmit without the OK.** **If `lib.ibkr.account_mode(ib)` is `LIVE`, start every approval question with "LIVE — real money:"** so the stakes are explicit.

Keep it tight: a handful of high-conviction names beats a long list.
