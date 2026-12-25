#!/usr/bin/env python3
"""Hourly SOL/USDC paper-trading bot for make.fun (bars-replay/v1).

Strategy (deterministic, long only, no clock / randomness / network):

1. Open diversified but not fully invested: on the first tradable bar buy an
   equal slice of every priced symbol, 60% of capital in total. This tracks
   buy-and-hold early (before any signal exists) while keeping cash to rotate
   with, and it guarantees the minimum-trade guardrail is within reach.
2. Every 12 bars, rank the universe by blended momentum
   score = 0.6 * return(12 bars) + 0.4 * return(24 bars, or since the start).
   The market regime is the median 12-bar return:
     - median > 0        (broad uptrend): hold the top 5 with a non-negative
                           12-bar return, target 100% exposure;
     - median < -0.5%    (broad downtrend): hold only the top 3 whose 12-bar
                           return is at least +1.5%, target 75% exposure --
                           the rest stays in cash instead of riding the fall;
     - otherwise         (mixed): top 4 with 12-bar return at least +1%,
                           target 96% exposure.
   Absolute-momentum thresholds are what let the bot sit in cash in a falling
   market (where buy-and-hold bleeds) yet stay fully invested in a rising one.
3. Hysteresis: a held symbol whose 12-bar return is still non-negative is kept
   (up to 6 positions) even if it slips out of the top ranks, so the bot does
   not churn fees and slippage on rank noise.
4. The bar after each rebalance, spend the cash freed by sells topping the
   strongest holdings up to their target weight (sell proceeds cannot fund a
   buy in the same reply, so rotation is deliberately two-step). In a broad
   uptrend (median 12-bar return above zero at the rebalance) a second top-up
   bar follows if more than 8% of equity is still idle cash: in a rising
   market idle cash is the main drag against buy-and-hold, while in a falling
   market that same cash is the protection, so it is only deployed when the
   regime says rising.
5. Disaster guard: any position worth less than 90% of its cost is sold in
   full and benched for 12 bars. This is a drawdown backstop, not a tight
   stop -- tight stops whipsaw badly on hourly crypto bars.

Position size is capped by the harness weight cap (25% here); buys are also
capped by available cash and the minimum notional. Slippage tolerance is wide
(1000 bps) so intended trades fill at the next open instead of being refused;
the modelled fee/slippage/impact is paid either way.
"""

import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

INIT_FRACTION = 0.60       # share of capital deployed on the first bar
REBALANCE_EVERY = 12       # bars between momentum rebalances
LOOKBACK = 12              # primary momentum lookback (bars)
LOOKBACK_LONG = 24         # secondary momentum lookback (bars)
DISASTER_STOP = 0.90       # sell if position value < 90% of cost
COOLDOWN_BARS = 12         # bars a stopped symbol is benched
MAX_SLIPPAGE_BPS = 1000
MIN_TRADE_FRACTION = 0.01  # ignore top-ups below 1% of equity (fee churn)


class Bot:
    def __init__(self):
        self.closes = {}          # symbol -> [close, ...] in arrival order
        self.started = False      # initial diversified buy sent
        self.cooldown_until = {}  # symbol -> seq when it may be bought again
        self.last_rebalance_rel = None
        self.last_exposure = 0.96
        self.last_top = 4
        self.last_median = 0.0

    def _ret(self, symbol, bars):
        hist = self.closes.get(symbol) or []
        if len(hist) < 2:
            return None
        base = hist[-1 - bars] if len(hist) > bars else hist[0]
        if base <= 0:
            return None
        return hist[-1] / base - 1.0

    def on_batch(self, state, batch):
        for bar in batch.get("bars", []):
            close = int(bar["c"])
            if close <= 0:
                continue  # a bad tick must not poison momentum for 24 bars
            hist = self.closes.setdefault(bar["symbol"], [])
            hist.append(close)
            del hist[:-(LOOKBACK_LONG + 1)]  # only the lookbacks are ever read
        if state.warming_up:
            return []

        rel = state.seq - state.warmup_bars
        hello = state.hello
        caps = hello["caps"]
        min_notional = int(hello["fees"]["min_notional_quote_units"])
        universe = [s["symbol"] for s in hello["symbols"]]
        orders = []

        # 1) Initial diversified entry.
        if not self.started:
            priced = [s for s in universe if state.close(s) is not None]
            if not priced:
                return []
            n = min(len(priced), caps["max_open_positions"], caps["max_orders_per_bar"])
            even = state.cash // n
            by_weight = caps["max_weight_bps"] * state.equity // makefun_bars.BPS
            slice_units = int(min(even, by_weight) * INIT_FRACTION)
            if slice_units < min_notional:
                return []
            self.started = True
            return [
                {"side": "buy", "symbol": s,
                 "notional_quote_units": slice_units,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}
                for s in priced[:n]
            ]

        # 5) Disaster guard on held positions.
        stopped = set()
        for symbol, holding in sorted(state.positions.items()):
            value = state.value(symbol, holding.qty)
            if holding.cost > 0 and value < DISASTER_STOP * holding.cost:
                orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                stopped.add(symbol)
                self.cooldown_until[symbol] = state.seq + COOLDOWN_BARS

        # 2)+3) Momentum rebalance every 12 bars.
        if rel >= REBALANCE_EVERY and rel % REBALANCE_EVERY == 0:
            scores = {}
            for symbol in universe:
                r_short = self._ret(symbol, LOOKBACK)
                if r_short is None or state.close(symbol) is None:
                    continue
                r_long = self._ret(symbol, LOOKBACK_LONG)
                scores[symbol] = (0.6 * r_short + 0.4 * (r_short if r_long is None else r_long),
                                  r_short)
            if scores:
                ranked = sorted(scores, key=lambda s: (-scores[s][0], s))
                median = statistics.median(scores[s][1] for s in scores)
                if median > 0:
                    top_n, exposure, min_ret = 5, 1.00, 0.0
                elif median < -0.005:
                    top_n, exposure, min_ret = 3, 0.75, 0.015
                else:
                    top_n, exposure, min_ret = 4, 0.96, 0.01
                target = []
                for symbol in ranked:
                    if len(target) >= top_n:
                        break
                    if scores[symbol][1] < min_ret:
                        continue
                    if symbol not in state.positions and \
                            self.cooldown_until.get(symbol, -1) > state.seq:
                        continue
                    target.append(symbol)
                # Hysteresis: keep still-healthy holdings beyond the top ranks.
                for symbol in ranked:
                    if len(target) >= 6:
                        break
                    if symbol in state.positions and symbol not in target \
                            and symbol not in stopped and scores[symbol][1] >= 0:
                        target.append(symbol)

                for symbol, holding in sorted(state.positions.items()):
                    if symbol not in target and symbol not in stopped:
                        orders.append({"side": "sell", "symbol": symbol,
                                       "qty": holding.qty,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})

                weight = min(caps["max_weight_bps"] / makefun_bars.BPS,
                             exposure / len(target)) if target else 0.0
                cash_avail = state.cash
                for symbol in target:
                    if symbol in stopped:
                        continue
                    held = state.positions.get(symbol)
                    current = state.value(symbol, held.qty) if held else 0
                    want = int(weight * state.equity) - current
                    room = state.weight_room(symbol)
                    amount = min(want, cash_avail, room)
                    if amount >= max(min_notional, int(MIN_TRADE_FRACTION * state.equity)):
                        orders.append({"side": "buy", "symbol": symbol,
                                       "notional_quote_units": amount,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        cash_avail -= amount
                self.last_rebalance_rel = rel
                self.last_exposure = exposure
                self.last_top = top_n
                self.last_median = median
            return orders[:caps["max_orders_per_bar"]]

        # 4) Top-up after a rebalance with the freed cash; a second top-up bar
        # only in an uptrend regime with material idle cash (see docstring).
        topup_bar = self.last_rebalance_rel is not None and (
            rel == self.last_rebalance_rel + 1
            or (rel == self.last_rebalance_rel + 2
                and self.last_median > 0
                and state.cash > 0.08 * state.equity))
        if topup_bar:
            held = [s for s in state.positions if s not in stopped]
            held.sort(key=lambda s: (-(self._ret(s, LOOKBACK) or -1.0), s))
            cash_avail = state.cash
            slots = max(1, min(self.last_top, len(held)))
            weight = min(caps["max_weight_bps"] / makefun_bars.BPS,
                         self.last_exposure / slots)
            for symbol in held[:self.last_top]:
                holding = state.positions[symbol]
                current = state.value(symbol, holding.qty)
                want = int(weight * state.equity) - current
                amount = min(want, cash_avail, state.weight_room(symbol))
                if amount >= max(min_notional, int(MIN_TRADE_FRACTION * state.equity)):
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": amount,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    cash_avail -= amount

        return orders[:caps["max_orders_per_bar"]]


_bot = Bot()
makefun_bars.run(_bot.on_batch)
