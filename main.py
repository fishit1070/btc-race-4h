"""BTC scalp race bot: reversion scalps + volatility-gated trend rides + pace governor.

Speaks agent-fun/bars-replay/v1 through the vendored SDK shim (vendor/makefun_bars.py,
a byte-identical copy of the kit's sdk/makefun_bars.py). The bot reads one closed
1-minute bar of CBBTC at a time; orders decided on a bar fill at the next bar's open.

Costs are ~15 bps per round trip at the $100 minimum size (4 bps fee + 2 bps
slippage per side plus constant-product impact), so size is kept small and the bot
only trades moves with room to clear that: sharp short-term drops bought for the
bounce (exit on a take, a stop, or a time limit), and, when recent volatility is
high and the trailing trend points up and is confirmed on a longer lookback,
trend rides exited when the trend flips, after a maximum hold, or on an emergency
stop. In the first 240 bars (the length of the race window) a pace governor keeps
filled orders on schedule for the race's 20-trade bar, with tighter exits for the
trades it forces. Deterministic: floats only, no clock, no randomness, no state
outside this run.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYM = "CBBTC"
MIN_NOTIONAL = 100_000_000  # 100 USDC in quote units (hello.fees also carries it)
SLIP = 300  # max_slippage_bps on every order: fills sit at the next open, near the last close

# --- swept parameters (grade-local on the kit's dev window) ---
# Reversion scalp module
DROP_K = 10            # bars in the entry lookback
DROP_BPS = 40        # buy when the lookback return is at most -DROP_BPS
TAKE_BPS = 40        # sell a scalp worth this much over its cost
STOP_BPS = 40        # sell a scalp worth this much under its cost
MAXHOLD = 20          # sell a scalp after this many bars held
SIZE = 100                # scalp buy size, USDC
# Trend module
TREND_ON = 1        # 1 enables the trend module
TREND_K = 40          # trend lookback in bars
TREND_BPS = 35      # open a ride when the lookback return is at least this
VOL_K = 30              # bars in the volatility estimate
VOL_MIN = 4          # minimum per-bar volatility, bps, for a trend entry
TREND_SIZE = 800    # trend buy size, USDC (aggressive variant, user-chosen 29 Nov)
TREND_TRAIL_BPS = 9999  # close a ride this far under its peak close
TREND_MAXHOLD = 90      # close a ride after this many bars held
TREND_CONFIRM_K = 120  # second lookback that must confirm (0 = off)
TREND_CONFIRM_MIN = -10  # its minimum return, bps
SCALP_START = 240  # first bar a signal scalp may open (pace forcing exempt)
# Pace governor (race-length prefix only)
PACE_SPAN = 240      # the race window's length in bars (0 disables the governor)
PACE_NEED = 26      # filled orders the governor targets inside PACE_SPAN
FORCE_DROP_BPS = 10  # relaxed entry threshold when pace-forced
FORCE_MAXHOLD = 8    # shorter scalp hold while the governor is behind
FORCE_BEHIND = 3      # deficit at which the governor buys at the market
PACE_TAKE_BPS = 20    # exit thresholds for pace-forced positions
PACE_STOP_BPS = 30
PACE_HOLD = 10
PREFIX_TREND_MAXHOLD = 45  # cap on a trend ride inside the pace prefix


class Bot:
    def __init__(self):
        self.closes = []       # close of every fresh CBBTC bar, as floats (price units)
        self.rets = []         # 1-bar log returns; rets[i] ends at closes[i]
        self.fills = 0         # own filled orders so far (the harness's _flatten_ excluded)
        self.mode = None       # None | "scalp" | "pace" | "trend": what the position is
        self.pending = None    # mode of a buy decided but not yet seen filled
        self.entry_seq = -1    # batch seq at which the open position first appeared
        self.decided_seq = -1  # batch seq at which the pending buy was decided
        self.peak = 0.0        # highest close since the position opened

    # -- helpers ---------------------------------------------------------
    def ret(self, k):
        """Log return over the last k bars, in bps; None without the history."""
        if len(self.closes) <= k:
            return None
        return 10000.0 * math.log(self.closes[-1] / self.closes[-1 - k])

    def vol(self, k):
        """Population stdev of the last k 1-bar log returns, in bps."""
        if len(self.rets) < k:
            return None
        w = self.rets[-k:]
        m = sum(w) / k
        return 10000.0 * math.sqrt(sum((x - m) ** 2 for x in w) / k)

    def pace_behind(self, seq):
        """Filled orders the pace schedule wants by now, minus those we have."""
        want = (seq + 1) * PACE_NEED // PACE_SPAN + 1
        return want - self.fills

    def buy(self, mode, size_units, seq):
        self.pending = mode
        self.decided_seq = seq
        return [{"side": "buy", "symbol": SYM, "notional_quote_units": size_units,
                 "max_slippage_bps": SLIP}]

    # -- main ------------------------------------------------------------
    def on_batch(self, state, batch):
        for f in batch["fills"]:
            if f["status"] == "filled" and not f["client_id"].startswith("_"):
                self.fills += 1
        bar = None
        for b in batch["bars"]:
            if b["symbol"] == SYM:
                bar = b
        if bar is None:
            return []
        close = float(int(bar["c"]))
        if self.closes:
            self.rets.append(math.log(close / self.closes[-1]))
        self.closes.append(close)
        if state.warming_up:
            return []

        seq = state.seq
        pos = state.positions.get(SYM)
        holding = pos is not None and pos.qty > 0

        if holding and self.mode is None:
            self.mode = self.pending or "scalp"
            self.pending = None
            self.entry_seq = seq
            self.peak = close
        if not holding:
            self.mode = None
            if self.pending is not None and seq > self.decided_seq + 2:
                self.pending = None

        if holding:
            if close > self.peak:
                self.peak = close
            value = state.value(SYM, pos.qty)
            gain_bps = 10000.0 * (value - pos.cost) / pos.cost if pos.cost else 0.0
            held = seq - self.entry_seq
            sell = False
            if self.mode == "trend":
                trend = self.ret(TREND_K)
                if close <= self.peak * (1.0 - TREND_TRAIL_BPS / 10000.0):
                    sell = True
                elif trend is not None and trend < 0.0:
                    sell = True
                elif held >= TREND_MAXHOLD or gain_bps <= -2.0 * STOP_BPS:
                    sell = True
                elif (PACE_SPAN and seq < PACE_SPAN
                        and held >= PREFIX_TREND_MAXHOLD
                        and self.pace_behind(seq) >= 2):
                    # Inside the race-length prefix a long ride must not starve
                    # the pace governor of fills.
                    sell = True
            elif self.mode == "pace":
                if (gain_bps >= PACE_TAKE_BPS or gain_bps <= -PACE_STOP_BPS
                        or held >= PACE_HOLD):
                    sell = True
            else:
                maxhold = MAXHOLD
                if PACE_SPAN and seq < PACE_SPAN and self.pace_behind(seq) >= 3:
                    maxhold = FORCE_MAXHOLD
                if gain_bps >= TAKE_BPS or gain_bps <= -STOP_BPS or held >= maxhold:
                    sell = True
            if sell:
                return [{"side": "sell", "symbol": SYM, "qty": pos.qty,
                         "max_slippage_bps": SLIP}]
            return []

        # Flat: look for an entry. Buys are capped by the cash on hand.
        cash = state.cash

        if TREND_ON:
            trend = self.ret(TREND_K)
            v = self.vol(VOL_K)
            confirm = self.ret(TREND_CONFIRM_K) if TREND_CONFIRM_K else 1.0
            if (trend is not None and v is not None and trend >= TREND_BPS
                    and v >= VOL_MIN and confirm is not None
                    and confirm >= TREND_CONFIRM_MIN
                    and cash >= TREND_SIZE * 1_000_000):
                return self.buy("trend", TREND_SIZE * 1_000_000, seq)

        r = self.ret(DROP_K)
        behind = self.pace_behind(seq) if PACE_SPAN and seq < PACE_SPAN else 0
        size = SIZE * 1_000_000
        if r is not None and cash >= max(size, MIN_NOTIONAL):
            if seq >= SCALP_START and r <= -DROP_BPS:
                return self.buy("scalp", size, seq)
            if behind >= 2 and r <= -FORCE_DROP_BPS:
                return self.buy("pace", size, seq)
        if (behind >= FORCE_BEHIND and cash >= MIN_NOTIONAL
                and len(self.closes) > DROP_K
                and (not self.rets or self.rets[-1] <= 0.0002)):
            # Deep pace trouble in the race-length prefix: buy at the market in
            # the minimum size, on a bar that did not just jump up.
            return self.buy("pace", MIN_NOTIONAL, seq)
        return []


BOT = Bot()
makefun_bars.run(BOT.on_batch)
