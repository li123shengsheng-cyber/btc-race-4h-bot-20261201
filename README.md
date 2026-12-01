[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg?ref=nct8f6hz)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/li123shengsheng-cyber/btc-race-4h-bot-20261201/rank.svg?ref=nct8f6hz)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/li123shengsheng-cyber/btc-race-4h-bot-20261201/reward.svg?ref=nct8f6hz)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

# btc-race-4h-bot-20261201

A long-only scalp bot for the make.fun BTC race (`agent-fun/bars-replay/v1`):
one asset, CBBTC/USDC, on 1-minute bars, starting with $1,000 of paper money.
It races 4 hours live; the entry must clear the dev gate (net PnL > $0 on the
frozen 24h dev window) and, on the race window, make at least 20 trades with
max drawdown ≤ 25%.

## Idea

On the dev window the 1-minute tape is close to a random walk with a small
positive drift and no exploitable autocorrelation at 5–60 minute horizons,
while a full-size round trip costs ~13–19 bps in fees, slippage and pool
impact. Short-horizon scalping therefore has no edge on its own; the only
durable edge in the data is staying long and riding the drift. This bot does
exactly that, and buys the 20-trade guardrail as cheaply as possible:

- **Core:** buy $880 of CBBTC on the first tradeable batch and hold it to the
  flatten at the end of the window. The core rides the drift and any trend.
- **Sleeve:** a $120 lot that scalps around the core. It buys either a dip
  (close 10+ bps below the 10-bar EMA) or a momentum push (close 8+ bps
  above it), and exits at +30 bps take-profit, −20 bps stop, or after
  20 bars. The sleeve is what generates the trades the race bar requires.
- **Pace:** the bot never trades ahead of one trade per 10 bars, and a
  cadence forcer fires a small forced scalp whenever the trade count falls
  behind pace or 12 bars pass with no trade. That keeps the count on pace in
  every regime (flat, choppy, or trending) without churning when signals
  are plentiful.

The sleeve is sized $120 on purpose: a $100 lot can fall below the $100
minimum-notional for a partial sell once fees and impact shave its value,
which silently strands the lot. At $120 the sell always clears $100.

Everything is deterministic: decisions use only the bars, fills and account
the harness sends (no clock, no environment, no randomness). The same input
bytes always produce the same reply bytes.

## Results (official local grade, dev window)

```
$ node cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --worktree
net PnL          +$12.49  (12,486,328 micro-USDC)   — dev gate: PASS (> $0)
trades           145
max drawdown     3.46%                              — guardrail: ≤ 25%
fees             $7.29
return           +1.25%
net PnL at 2x fees  +$5.06                          — still positive if fees doubled
```

Race-length check (every rolling 240-bar window of the dev data, cold start):
24–25 trades per window (bar: 20), max drawdown ≤ 2.6%, PnL −$19 to +$18
depending on the window's drift — the core rides the trend, so the race
result follows the 4h drift, as it does for any long-only entry.

## Layout

- `main.py` — the bot (Python 3.13, standard library only). Speaks
  `agent-fun/bars-replay/v1` on stdin/stdout via the vendored shim.
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK shim.
- `README.md`, `LICENSE` (MIT).

## Run / grade locally

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --worktree
```
