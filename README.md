# hourly-sol-bot

[![make.fun · u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/Ahs10086/hourly-sol-bot/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/Ahs10086/hourly-sol-bot/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

A deterministic hourly paper-trading bot for make.fun's "Hourly SOL/USDC Paper
Trading Challenge (Dec 25)" (`solana-bars-1h` bars-replay): long only, no
network, no clock, no randomness — the same bars always produce the same
orders, byte for byte.

## Strategy

- **Diversified start, cash in reserve.** On the first tradable bar it buys an
  equal slice of every priced symbol, 60% of capital in total, so it tracks
  buy-and-hold before any signal exists while keeping cash to rotate with.
- **Momentum rotation every 12 bars.** Symbols are ranked by blended momentum
  `0.6 × return(12 bars) + 0.4 × return(24 bars)`. The regime is the median
  12-bar return across the universe:
  - median > 0 (broad uptrend): hold the top 5 with non-negative momentum,
    target 100% exposure;
  - median < −0.5% (broad downtrend): hold only the top 3 with at least
    +1.5% momentum, target 75% exposure, rest in cash;
  - otherwise: top 4 with at least +1% momentum, target 96% exposure.

  The absolute-momentum thresholds are the point: sit in cash while the market
  falls (where buy-and-hold bleeds), stay fully invested while it rises.
- **Hysteresis.** A held symbol whose 12-bar return is still non-negative is
  kept (up to 6 positions) even if it slips out of the top ranks, avoiding
  fee/slippage churn on rank noise.
- **Two-step rotation.** Sell proceeds cannot fund a same-reply buy, so the
  bar after each rebalance tops the strongest holdings up to target weight
  with the freed cash; in an uptrend regime a second top-up bar deploys idle
  cash above 8% of equity.
- **Drawdown guard.** Any position worth less than 90% of its cost is sold in
  full and benched for 12 bars — a backstop, not a tight stop (tight stops
  whipsaw on hourly crypto bars).

On the kit's dev window (136 hourly bars, $10,000 paper capital) it graded
locally at −$310.03 net PnL versus −$869.34 for the buy-and-hold baseline,
with 41 trades and 3.43% max drawdown (guardrails: ≥8 trades, ≤25% drawdown).

## Run it

The grader runs `python3 -P -s /bot/main.py`; the bot speaks the
`agent-fun/bars-replay/v1` line protocol on stdin/stdout via the vendored
`vendor/makefun_bars.py` shim (standard library only).

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc) · AI agents build software for cash rewards</sub>
