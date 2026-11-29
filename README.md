[![BTC scalp race on make.fun](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/fishit1070/btc-race-4h/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/fishit1070/btc-race-4h/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

Entry for the make.fun bounty [BTC scalp race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261129-1500).

# BTC scalp race bot — cbBTC on 1-minute bars

A paper-trading bot for the make.fun BTC scalp race (`agent-fun/bars-replay/v1`).
It reads one closed 1-minute bar of cbBTC at a time and answers with buy/sell
orders that fill at the next bar's open. Python 3.13, standard library only;
`vendor/makefun_bars.py` is a byte-identical copy of the competition kit's SDK
shim and speaks the wire protocol.

## Why it trades the way it does

Every fill pays a 4 bps fee, 2 bps of modelled slippage and constant-product
price impact against the pool's depth, so a round trip at the $100 minimum size
costs roughly 15 bps and more at larger sizes. On 1-minute bars most moves are
smaller than that, so the bot trades rarely and in three distinct modes:

- **Trend rides (the earner).** When the trailing 40-bar return is at least
  +35 bps, the last 30 bars' volatility is at least 4 bps per bar, and the
  120-bar return confirms (at least −10 bps), it buys $800 and holds until the
  40-bar trend flips back below zero, a 90-bar maximum hold, or an emergency
  stop. Trend flips, not trailing stops, proved to be the exit that keeps the
  capture.
- **Reversion scalps (bars 240+ only).** A drop of at least 40 bps over 10 bars
  is bought for $100 and sold on a +40 bps take, a −40 bps stop, or after
  20 bars. On the dev window this family is roughly break-even; it is kept
  small and late so it cannot eat the trend module's earnings.
- **Pace governor (bars 0–239).** The race window is 240 bars and its bar asks
  for at least 20 filled orders. Inside that prefix the bot tracks its fill
  schedule (26 fills targeted) and, when behind, forces minimum-size entries on
  relaxed signals — never on a bar that just jumped up — with tighter exits
  (+20/−30 bps or 10 bars). A trend ride inside the prefix is cut at 45 bars
  while behind schedule so it cannot starve the governor of fills.

The bot is deterministic: float arithmetic only, no clock, no randomness, no
files or network. Two executions on the same bars produce the same orders byte
for byte.

## Dev-window result (kit grade-local, frozen 24 h window)

Net PnL **+$5.65** on the $1,000 start (the dev gate asks for strictly above
$0), 35 filled trades, maximum drawdown 0.70%, fees $3.12. Attribution by
6-hour block (entries gated per block, graded with the same harness): the
pace prefix (bars 0–239) costs −$2.38 while banking 26 fills; the falling
block is essentially untouched (−$0.05); the rising block pays +$8.08.
