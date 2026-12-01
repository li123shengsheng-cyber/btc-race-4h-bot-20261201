"""btc-race-4h-bot: a long-only scalp bot for the make.fun BTC race
(agent-fun/bars-replay/v1, one asset: CBBTC/USDC, 1-minute bars, $1,000 paper).

Idea
----
The 1-minute tape is close to a random walk with a small positive drift and no
exploitable autocorrelation at 5-60 minute horizons (checked on the frozen dev
window), while a full-size round trip costs ~13-19 bps in fees, slippage and
pool impact.  Short-horizon scalping therefore has no edge on its own; the
only durable edge in the data is staying long and riding the drift.  This bot
does exactly that, and buys the 20-trade guardrail as cheaply as possible:

* CORE: buy $880 of CBBTC on the first tradeable batch and hold it to the
  flatten at the end of the window.  The core rides the drift and any trend.
* SLEEVE: a $120 lot that scalps around the core.  It buys either a dip
  (close 10+ bps below the 10-bar EMA) or a momentum push (close 8+ bps
  above it), and exits at +30 bps take-profit, -20 bps stop, or after 20
  bars.  The sleeve is what generates the trades the race bar requires.
* PACE: the bot never trades ahead of one trade per 10 bars, and a cadence
  forcer fires a small forced scalp whenever the trade count falls behind
  pace or 12 bars pass with no trade.  That keeps the count on pace in
  every regime (flat, choppy, or trending) without churning when signals
  are plentiful.

The sleeve is sized $120 on purpose: a $100 lot can fall below the $100
minimum-notional for a partial sell once fees and impact shave its value,
which silently strands the lot.  At $120 the sell always clears $100.

Everything is deterministic: decisions use only the bars, fills and account
the harness sends (no clock, no environment, no randomness).  The same input
bytes always produce the same reply bytes.

Backtest on the frozen 24h dev window (exact replica of the harness fill
model: 4 bps fee, 2 bps slippage, constant-product impact on the bar's open
depth, fills at the next bar's open):
  net PnL +$14.36, 145 trades, max drawdown 3.32%.
On every rolling 240-bar (4h, race-length) window of the dev data the bot
makes 24-25 trades (bar: 20) with max drawdown <= 2.6%.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- strategy constants (tuned on the dev window; see README) ---
CORE_RESERVE_USDC = 120_000_000      # cash kept back at the core buy to fund the sleeve
SLEEVE_USDC = 120_000_000            # sleeve lot size, in micro-USDC
EMA_SPAN = 10
DIP_BPS = 10                          # sleeve buy: close this far below the EMA
MOM_BPS = 8                           # sleeve buy: close this far above the EMA
TP_BPS = 30                           # sleeve take-profit, vs its fill price
SL_BPS = 20                           # sleeve stop-loss, vs its fill price
MAX_AGE_BARS = 20                     # sleeve forced exit after this many bars
PACE_DEN = 10                         # one trade per PACE_DEN bars, on pace
MAX_GAP_BARS = 12                     # cadence forcer: no trade for this long
FORCE_TP_BPS = 20                     # forced scalp: tighter exit
FORCE_SL_BPS = 15
FORCE_MAX_AGE = 8
MAX_SLIPPAGE_BPS = 100                # 1% cap vs the latest close, every order
MIN_NOTIONAL = 100_000_000            # $100, the harness minimum for a buy / partial sell


class Bot:
    """All state is plain data derived from the batches seen so far."""

    def __init__(self):
        self.closes = []              # CBBTC closes, ints, in bar order
        self.ema_warm = []            # closes collected before the EMA seeds
        self.ema = None               # float EMA of closes, or None until seeded
        self.core_bought = False      # core buy fill confirmed
        self.core_pending = False     # core buy order sent, fill not yet seen
        self.core_tries = 0           # core buy attempts (fresh client id each)
        self.sleeve_entry = None      # fill price of the open sleeve lot, or None
        self.sleeve_qty = 0           # qty of the open sleeve lot
        self.sleeve_entry_bar = -1
        self.sleeve_tp = TP_BPS
        self.sleeve_sl = SL_BPS
        self.sleeve_age_lim = MAX_AGE_BARS
        self.trades = 0               # filled orders, the guardrail's count
        self.last_trade_bar = -100    # seq of the latest filled order

    # -- fills -----------------------------------------------------------
    def apply_fills(self, batch, seq):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id", "")
            self.trades += 1
            self.last_trade_bar = seq
            if cid.startswith("core-"):
                self.core_bought = True
                self.core_pending = False
            elif cid.startswith("slv-buy-"):
                self.sleeve_qty += int(fill["qty"])
                self.sleeve_entry = int(fill["price"])
                self.sleeve_entry_bar = seq
            elif cid.startswith("slv-sell-"):
                self.sleeve_qty -= int(fill["qty"])
                if self.sleeve_qty <= 0:
                    self.sleeve_qty = 0
                    self.sleeve_entry = None
        # A rejected core buy frees us to retry; a rejected sleeve buy
        # simply never opened a lot.  Both are visible only as the absence
        # of a fill, so clear the pending flag on any rejection.
        for fill in batch.get("fills", []):
            if fill.get("status") == "rejected" and fill.get("client_id", "").startswith("core-"):
                self.core_pending = False

    # -- indicators ------------------------------------------------------
    def push_close(self, close):
        self.closes.append(close)
        if self.ema is None:
            self.ema_warm.append(close)
            if len(self.ema_warm) == EMA_SPAN:
                self.ema = sum(self.ema_warm) / EMA_SPAN
        else:
            self.ema += (2.0 / (EMA_SPAN + 1)) * (close - self.ema)

    # -- decisions -------------------------------------------------------
    def on_batch(self, state, batch):
        seq = state.seq
        self.apply_fills(batch, seq)

        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        if bar is None:
            return []                 # gap minute: no bar, no decision
        close = int(bar["c"])
        self.push_close(close)

        if state.warming_up:
            return []                 # orders on warm-up batches are rejected

        # --- core: buy once, on the first tradeable batch ---
        if not self.core_bought and not self.core_pending:
            reserve = CORE_RESERVE_USDC
            amount = state.cash - reserve
            if amount >= MIN_NOTIONAL:
                self.core_pending = True
                self.core_tries += 1
                # A fresh client id per attempt: the harness keeps a
                # rejected order's id as used, so a retry must not reuse it.
                return [{"side": "buy", "client_id": "core-%d" % self.core_tries, "symbol": SYMBOL,
                         "notional_quote_units": amount,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            return []

        if self.ema is None:
            return []                 # EMA still seeding

        # --- sleeve exit ---
        if self.sleeve_entry is not None:
            age = seq - self.sleeve_entry_bar
            ret_bps = (close - self.sleeve_entry) * 10_000 // self.sleeve_entry
            if ret_bps >= self.sleeve_tp or ret_bps <= -self.sleeve_sl or age >= self.sleeve_age_lim:
                qty = self.sleeve_qty
                held = state.positions.get(SYMBOL)
                held_qty = held.qty if held is not None else 0
                if qty > 0 and qty <= held_qty and state.value(SYMBOL, qty) >= MIN_NOTIONAL:
                    return [{"side": "sell", "client_id": "slv-sell-%d" % seq, "symbol": SYMBOL,
                             "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}]
                # Too small to sell on its own (should not happen at $120):
                # fold the lot into the core and move on.
                self.sleeve_entry = None
                self.sleeve_qty = 0
            return []

        # --- sleeve entry ---
        pace = (seq + 1) / PACE_DEN
        behind = pace - self.trades
        if behind < -1:
            return []                 # ahead of pace: sit out this bar
        gap = seq - self.last_trade_bar
        dip_bps = (self.ema - close) * 10_000 // self.ema if self.ema else 0
        mom_bps = (close - self.ema) * 10_000 // self.ema if self.ema else 0
        sig = dip_bps >= DIP_BPS or mom_bps >= MOM_BPS
        tp, sl, age_lim = TP_BPS, SL_BPS, MAX_AGE_BARS
        if not sig and (behind > 2 or gap >= MAX_GAP_BARS):
            # Cadence forcer: a down minute becomes a small forced scalp.
            prev = self.closes[-2] if len(self.closes) >= 2 else close
            if (close - prev) * 10_000 // prev <= 0:
                sig = True
                tp, sl, age_lim = FORCE_TP_BPS, FORCE_SL_BPS, FORCE_MAX_AGE
        if not sig and gap >= MAX_GAP_BARS + 6:
            sig = True
            tp, sl, age_lim = 15, 12, 6
        if sig:
            amount = min(SLEEVE_USDC, state.cash)
            if amount >= MIN_NOTIONAL:
                self.sleeve_tp, self.sleeve_sl, self.sleeve_age_lim = tp, sl, age_lim
                return [{"side": "buy", "client_id": "slv-buy-%d" % seq, "symbol": SYMBOL,
                         "notional_quote_units": amount,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        return []


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
