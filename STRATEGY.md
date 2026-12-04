# Strategy: slow EMA trend filter with a trailing stop

## The idea

The bot trades ETH, SOL and RAY against BTC on 15-minute candles, long only,
one position per asset at a time, and trades rarely: 5 filled trades over the
288-step practice window, each held for hours. The practice window taught two
things that shape the whole design:

1. **Single-candle momentum loses.** The kit's momentum baseline (buy an up
   candle, sell a down candle) scores 0.6209 on practice: 440 trades, 21%
   worst drawdown. At 15 minutes the candle-to-candle direction is mostly
   noise (lag-1 return autocorrelation is slightly negative), and the 0.3% fee
   plus the one-candle fill lag eats every small win.
2. **The money is in the multi-hour trend.** All three assets end the practice
   window +7% to +10% against BTC, but almost all of it arrives in the last
   24 hours (+9% to +12% per asset). A bot that waits for a real trend, rides
   it, and stays out of the chop keeps most of that move with a shallow
   drawdown.

## The rules

Per asset, the bot keeps two exponential moving averages of the close, in
exact integer math (prices are pBTC integers; EMAs are scaled by 1,000,000):

- **Fast EMA, 12 candles (3 hours).** Slow EMA, 24 candles (6 hours).

**Buy** — `{"action": "buy", "pct": 30}` — when all of these hold:

- the fast EMA sits at least **0.5% above** the slow EMA (a real trend, not a
  one-candle wiggle);
- the candle's close is above the fast EMA (price confirms the trend);
- the close is not more than **2% below the long EMA (48 candles, 12h)**
  once it has warmed up (50 closes) — a strong 12-hour downtrend regime,
  where a fast/slow crossover is a bull trap, not a trend to ride. On the
  practice window the filter never binds (all buys happen with the close
  above the long EMA), so the score is unchanged at 1.0349; it exists to
  keep the bot out of fake breakouts on unseen windows.
- the EMAs have warmed up (26 closes seen) and the asset is not resting after
  a sell.

The buy is 30% of total holdings, so three assets can be held at once without
ever risking an insufficient-balance rejection, and a single wrong call costs
at most a third of the book.

**Sell** — `{"action": "sell", "pct": 100}` — the whole position, when either
of these fires:

- the fast EMA falls back below the slow EMA (the trend broke); or
- the close falls **3.5% below the highest close since entry** — a trailing
  stop measured in BTC terms. The score multiplies final BTC by
  (1 − worst drawdown), so capping the give-back matters as much as catching
  the move; the stop is what keeps the practice drawdown at 1.78%.

After a sell the asset rests **4 steps (1 hour)** before it may be bought
again, so a choppy candle cannot whipsaw the bot straight back in. No order is
sent on the last step: it could never fill.

## Fill tracking

An order fills at the open of the asset's next candle, so the bot marks a
pending buy as held (entry = that candle's open, trailing-stop peak = its
close) only when the next line for the asset closes exactly 15 minutes after
the decision. A later line means the order was rejected (no candle at the next
step) and the position is unchanged. A sell clears the position the same way
and starts the rest.

## Practice-window results (grade-local, process driver)

| | Score (pBTC) | Final BTC | Worst drawdown | Trades |
|---|---|---|---|---|
| This bot | **1,034,891,627,208** (1.0349) | 1.0537 | 1.78% | 5 |
| Momentum baseline | 620,892,344,722 (0.6209) | 0.7880 | 21.20% | 440 |
| Hold (no trades) | 1,000,000,000,000 (1.0000) | 1.0000 | 0% | 0 |

Per 96-step block the bot scores 1.0000 / 0.9930 / 1.0357: it does not trade
at all in the flat first day, loses 0.7% on one early RAY trade in the second
day, and rides the third day's rally in all three assets. On a time-reversed
(downtrend) copy of the practice window it scores 0.9892 with 2 trades — the
filter keeps it mostly out when there is no uptrend to ride.

## What it does not do

No randomness, no clock, no network, no files, no model calls: the same
candles always give the same decision on every line. It never shorts, never
uses leverage, never trades BTC itself, and never sizes above 30% of holdings
on one buy.
