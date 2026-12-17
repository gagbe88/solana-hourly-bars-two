"""Solana hourly bars entry: a two name momentum book with a hard volatility brake.

Paper trading only. Every hour the bot appends the symbol's close to its own history, then
measures three things over that history: a blend of the 6, 12 and 24 hour log returns, the
standard deviation of the hourly returns, and how often the hourly returns were positive. The
blend is divided by a volatility term that grows faster than the volatility itself, and is then
scaled by the hit rate, so a name earns a place only when its rise is both smooth and steady.
The two best names that clear the bar are held, the calmer of the two at a larger share of equity
than the jumpier one, and the book rebalances every four bars. Each slot is sized at 16 to 18
percent rather than near the 22 percent cap, because two names that each pay a fee on every shift
lose more to costs than the extra size ever earns back. A name leaves when its blend turns
negative, when it is 6.5 percent under its cost, or when the ranking moves on.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

HORIZON_WEIGHTS = ((6, 0.40), (12, 0.35), (24, 0.25))
VOL_BARS = 24
VOL_AVERSION = 8.0
MIN_BARS = 8

HOLDINGS = 2
WEIGHT_CENTER_BPS = 1600
WEIGHT_MIN_BPS = 1500
WEIGHT_MAX_BPS = 1800
REBALANCE_BARS = 4
DRIFT_BPS = 400
STOP_BPS = 650
ENTRY_BLEND = 0.002

BRAKE_BPS = 800
BRAKE_WEIGHT_BPS = 1500
LOCKOUT_BPS = 1600
PROBE_BPS = 1500

BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 700
IMPACT_CAP_BPS = 60
BPS = 10_000
HOUR_MS = 3_600_000


class Book:
    def __init__(self, hello):
        self.universe = [s["symbol"] for s in hello["symbols"]]
        self.history = {sym: [] for sym in self.universe}
        self.stamp = {}
        self.floor_notional = int(hello["fees"]["min_notional_quote_units"])
        self.weight_cap_bps = int(hello["caps"]["max_weight_bps"])
        self.peak = None
        self.last_shift = None

    # ---------------------------------------------------------------- inputs

    def _learn(self, batch):
        for bar in batch["bars"]:
            sym = bar["symbol"]
            series = self.history.get(sym)
            if series is None or bar["t"] <= self.stamp.get(sym, -1):
                continue
            self.stamp[sym] = bar["t"]
            series.append(int(bar["c"]))
            if len(series) > 200:
                del series[:-200]

    def _has_bar(self, sym, batch):
        seen = self.stamp.get(sym)
        return seen is not None and abs(batch["t"] - seen) <= HOUR_MS

    # ---------------------------------------------------------------- signal

    def _log_blend(self, series):
        last = series[-1]
        if last <= 0:
            return None
        acc = 0.0
        total = 0.0
        for back, share in HORIZON_WEIGHTS:
            if len(series) <= back:
                continue
            base = series[-1 - back]
            if base <= 0:
                return None
            acc += share * math.log(last / base)
            total += share
        return None if total <= 0.0 else acc / total

    def _hourly(self, series):
        span = min(VOL_BARS, len(series) - 1)
        if span < 6:
            return None
        moves = []
        for i in range(len(series) - span, len(series)):
            prev = series[i - 1]
            if prev <= 0:
                return None
            moves.append(series[i] / prev - 1.0)
        mean = sum(moves) / len(moves)
        var = sum((m - mean) ** 2 for m in moves) / (len(moves) - 1)
        ups = sum(1 for m in moves if m > 0.0) / len(moves)
        return math.sqrt(var), ups

    def signals(self):
        """{symbol: (score, blend, sigma)} for every name with enough history."""
        out = {}
        for sym in self.universe:
            series = self.history[sym]
            if len(series) < MIN_BARS:
                continue
            blend = self._log_blend(series)
            stats = self._hourly(series)
            if blend is None or stats is None:
                continue
            sigma, ups = stats
            # The penalty outgrows the volatility itself, so a violent name needs a far larger
            # rise than a calm one to reach the same score.
            risk = sigma * (1.0 + VOL_AVERSION * sigma) * math.sqrt(VOL_BARS)
            if risk <= 1e-12:
                continue
            out[sym] = (blend / risk * (0.5 + ups), blend, sigma)
        return out

    # ---------------------------------------------------------------- sizing

    def _weights(self, picks, signals, brake):
        """Split the book between the picks, the calmer name getting the larger share."""
        if brake:
            return {picks[0]: BRAKE_WEIGHT_BPS} if picks else {}
        sigmas = [signals[sym][2] for sym in picks] or [0.0]
        anchor = min(sigmas) or 1e-9
        plan = {}
        for sym in picks:
            sigma = signals[sym][2] or anchor
            scaled = int(WEIGHT_CENTER_BPS * anchor / sigma)
            plan[sym] = max(WEIGHT_MIN_BPS, min(WEIGHT_MAX_BPS, scaled, self.weight_cap_bps))
        return plan

    def _queue_buy(self, state, sym, budget, cash_left, orders):
        amount = min(budget, state.weight_room(sym), cash_left)
        while amount >= self.floor_notional and state.impact_bps(sym, amount) > IMPACT_CAP_BPS:
            amount = amount * 2 // 3
        if amount < self.floor_notional or amount > cash_left:
            return cash_left
        orders.append(
            {
                "side": "buy",
                "symbol": sym,
                "notional_quote_units": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        return cash_left - amount

    @staticmethod
    def _queue_sell(sym, position, orders):
        orders.append(
            {
                "side": "sell",
                "symbol": sym,
                "qty": position.qty,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            }
        )

    # ---------------------------------------------------------------- decisions

    def decide(self, state, batch):
        self._learn(batch)
        if state.warming_up or state.equity <= 0:
            return []

        equity = state.equity
        self.peak = equity if self.peak is None else max(self.peak, equity)
        give_back_bps = (self.peak - equity) * BPS // self.peak
        brake = give_back_bps >= BRAKE_BPS
        locked = give_back_bps >= LOCKOUT_BPS

        signals = self.signals()
        if not signals:
            return []
        order = sorted(signals, key=lambda s: (-signals[s][0], s))
        positions = state.positions
        orders = []

        # Leave takers: momentum gone, or the trade sits well under its cost.
        leaving = set()
        for sym in sorted(positions):
            position = positions[sym]
            if position.qty <= 0:
                continue
            info = signals.get(sym)
            sunk = position.cost > 0 and (position.cost - state.value(sym, position.qty)) * BPS >= position.cost * STOP_BPS
            if info is None or info[1] <= 0.0 or sunk:
                leaving.add(sym)
                self._queue_sell(sym, position, orders)

        # The picks: names above the entry bar, with a held name preferred on a near tie.
        ranked = []
        for i, sym in enumerate(order):
            score, blend, _sigma = signals[sym]
            if score <= 0.0 or blend <= ENTRY_BLEND or sym in leaving or not self._has_bar(sym, batch):
                continue
            position = positions.get(sym)
            on_book = position is not None and position.qty > 0
            ranked.append((i - (1.0 if on_book else 0.0), i, sym))
        ranked.sort()
        picks = [sym for _key, _i, sym in ranked[:HOLDINGS]]

        # Nothing clears the entry bar: hold one small probe while the leading name turns up.
        probe = None
        if not picks and order and not brake:
            best = order[0]
            series = self.history[best]
            if len(series) >= 7 and series[-7] > 0 and series[-1] > series[-7] and self._has_bar(best, batch):
                picks = [best]
                probe = best

        shift_due = self.last_shift is None or state.seq - self.last_shift >= REBALANCE_BARS
        plan = self._weights(picks, signals, brake)
        if probe is not None:
            plan = {probe: PROBE_BPS}

        if shift_due:
            for sym in sorted(positions):
                if sym in picks or sym in leaving or positions[sym].qty <= 0:
                    continue
                self._queue_sell(sym, positions[sym], orders)
            self.last_shift = state.seq

        # A locked book adds nothing new until it climbs back above the lockout.
        cash_left = state.cash
        if not locked:
            for sym in picks:
                budget = equity * plan.get(sym, WEIGHT_MIN_BPS) // BPS
                position = positions.get(sym)
                if position is None or position.qty <= 0:
                    if shift_due:
                        cash_left = self._queue_buy(state, sym, budget, cash_left, orders)
                    continue
                if not shift_due:
                    continue
                shortfall = budget - state.value(sym, position.qty)
                if shortfall * BPS < equity * DRIFT_BPS:
                    continue
                cash_left = self._queue_buy(state, sym, shortfall, cash_left, orders)

        return orders


def main():
    book = None

    def on_hello(state):
        nonlocal book
        book = Book(state.hello)

    makefun_bars.run(lambda state, batch: book.decide(state, batch), on_hello=on_hello)


if __name__ == "__main__":
    main()
