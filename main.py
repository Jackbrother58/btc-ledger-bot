# btc-ledger-bot: trend-following bot for make.fun's "BTC Ledger" bounty.
#
# Protocol (agent-fun/btc-ledger/v1): the bot reads one closed 15-minute candle
# per line on stdin, quoted in BTC (pBTC per whole unit), and answers each line
# with exactly one decision line: {"action":"hold"}, {"action":"buy","pct":N}
# or {"action":"sell","pct":N}, N a whole number 20..100. The bot starts with
# 1 BTC, pays a 0.3% fee per trade, and every order fills at the open of the
# asset's next candle. The score is final BTC x (1 - worst drawdown).
#
# Strategy (see STRATEGY.md for the full write-up): a slow EMA trend filter
# per asset, one position per asset at a time, few trades held for hours.
#   - Buy 30% of total holdings (pct 30) when the trend turns up: the fast
#     EMA (12 candles = 3h) sits at least 0.5% above the slow EMA (24 candles
#     = 6h) and the candle's close is above the fast EMA. The buy fills at the
#     next candle's open, so the entry price is that open.
#   - Regime filter: no buy while the close sits more than 2% below the long
#     EMA (48 candles = 12h) — the 12-hour trend is a strong downtrend, so a
#     short EMA12/EMA24 crossover there is a bull trap, not a trend to ride.
#   - Sell 100% (pct 100) when the trend breaks: the fast EMA falls below the
#     slow EMA, or the close falls 3.5% below the highest close since entry
#     (a trailing stop in BTC terms, which caps the drawdown the score punishes).
#   - After a sell, the asset rests 4 steps (1 hour) before it may be bought
#     again, so a choppy candle cannot whipsaw the bot straight back in.
#   - No new order on the last step: an order decided there could never fill.
#
# Everything is integer math (Python ints on the exact pBTC strings, EMAs kept
# scaled by 1_000_000), so two runs give the same decision on every candle:
# no randomness, no clock, no network, no files, standard library only.

import json
import sys

STEP_MS = 15 * 60_000          # one candle every 15 minutes
SCALE = 1_000_000              # EMA fixed-point scale (millionths)
FAST_N = 12                    # fast EMA length, in candles
SLOW_N = 24                    # slow EMA length, in candles
LONG_N = 48                    # long EMA length, in candles (12h regime)
GAP_IN = 5_000                 # enter only when fast EMA beats slow by 0.5%
REGIME_DROP = 20_000           # block buys when close is 2% below long EMA
TRAIL = 35_000                 # trailing stop: 3.5% below the peak close
BUY_PCT = 30                   # buy spends 30% of total holdings
SELL_PCT = 100                 # sell closes the whole position
COOL_STEPS = 4                 # rest after a sell before re-buying, in steps
LAST_STEP = 287                # 288 steps: an order on step 287 never fills
HOLD = {"action": "hold"}


class AssetState:
    """One asset's view: its closes seen, its EMAs, whether the bot holds it,
    the order still waiting to fill, and the trailing-stop peak."""

    __slots__ = ("closes", "ema_fast", "ema_slow", "ema_long", "held",
                 "pending", "peak", "cool")

    def __init__(self):
        self.closes = 0
        self.ema_fast = None
        self.ema_slow = None
        self.ema_long = None
        self.held = False
        self.pending = None      # None or (side, t) of the order decided
        self.peak = 0            # highest close since entry, pBTC
        self.cool = 0            # steps left before this asset may be bought


def ema_update(ema, price, n):
    """One EMA step in scaled integers: alpha = 2 / (n + 1)."""
    return ema + ((price * SCALE - ema) * 2) // (n + 1)


class Bot:
    def __init__(self):
        self.states = {}
        self.step = -1
        self.last_t = None

    def state(self, asset):
        s = self.states.get(asset)
        if s is None:
            s = AssetState()
            self.states[asset] = s
        return s

    def decide(self, line):
        """The decision for one candle line: hold, or a buy/sell with its pct."""
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        open_, close = c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)

        if self.last_t != t:
            self.step += 1
            self.last_t = t
        s = self.state(asset)

        # The order decided on this asset's previous line filled at this
        # candle's open only when this is the very next step: a buy leaves the
        # bot holding from this open, a sell leaves it flat. A later line means
        # the order was rejected (no candle at the next step) and nothing changed.
        pending = s.pending
        if pending is not None and t == pending[1] + STEP_MS:
            if pending[0] == "buy":
                s.held = True
                s.peak = k
            else:
                s.held = False
                s.peak = 0
                s.cool = COOL_STEPS
        s.pending = None
        if s.cool > 0:
            s.cool -= 1

        # Feed this candle's close into the EMAs (seeded at the first close).
        s.closes += 1
        if s.ema_fast is None:
            s.ema_fast = k * SCALE
            s.ema_slow = k * SCALE
            s.ema_long = k * SCALE
        else:
            s.ema_fast = ema_update(s.ema_fast, k, FAST_N)
            s.ema_slow = ema_update(s.ema_slow, k, SLOW_N)
            s.ema_long = ema_update(s.ema_long, k, LONG_N)

        # No new order on the last step: it could never fill.
        if self.step >= LAST_STEP:
            return HOLD

        # Holding: sell the whole position when the trend breaks or the
        # trailing stop trips, else hold through the candle.
        if s.held:
            if k > s.peak:
                s.peak = k
            if k * SCALE < s.peak * (SCALE - TRAIL):
                s.pending = ("sell", t)
                return {"action": "sell", "pct": SELL_PCT}
            if s.ema_fast < s.ema_slow:
                s.pending = ("sell", t)
                return {"action": "sell", "pct": SELL_PCT}
            return HOLD

        # Flat: buy 30% only on a confirmed uptrend, after the EMAs have
        # warmed up and the post-sell rest has run out. The regime filter
        # blocks the buy while the close sits more than 2% below the long
        # EMA (48 candles): a strong 12-hour downtrend, where a fast/slow
        # crossover is a trap rather than a trend. It only applies once the
        # long EMA has warmed up (50 closes); before that it cannot judge.
        if s.cool > 0 or s.closes < SLOW_N + 2:
            return HOLD
        gap = (s.ema_fast - s.ema_slow) * SCALE // max(s.ema_slow, 1)
        regime_ok = (s.closes < LONG_N + 2
                     or k * SCALE * SCALE >= s.ema_long * (SCALE - REGIME_DROP))
        if gap >= GAP_IN and k * SCALE >= s.ema_fast and regime_ok:
            s.pending = ("buy", t)
            return {"action": "buy", "pct": BUY_PCT}
        return HOLD


def main():
    """Answer every line on stdin with one decision line on stdout, flushed at
    once, until end of input, then exit."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
