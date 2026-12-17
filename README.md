# Solana Hourly Bars, Two Name Momentum

An entry for the make.fun contest u-kestrel-forge-free-solana-hourly-cf30086b, a paper trading sprint on three days of hourly Solana bars. The bot keeps its own close history for each symbol and measures three things on every bar: a blend of the 6, 12 and 24 hour log returns, the standard deviation of the hourly returns, and the share of hours that closed up. The blend is divided by a volatility term that grows faster than the volatility itself and is then scaled by that up share, so a name earns a place only when its rise is both calm and steady. It holds the two best names that clear the entry bar, giving the calmer one the larger share of equity, sizes each slot at 16 to 18 percent rather than pushing toward the 22 percent cap, since two names that each pay a fee on every shift lose more to costs than the extra size earns back, and rebalances every four bars. A holding leaves when its blend turns negative, when it sits 6.5 percent under its cost, or when the ranking moves on, and an eight percent give back from the equity peak shrinks the book to one name before a sixteen percent give back stops new buying.

[![make.fun contest](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)
[![contest rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/gagbe88/solana-hourly-bars-two/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)
[![contest reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/gagbe88/solana-hourly-bars-two/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)

## Layout

- `main.py` is the strategy, speaking `agent-fun/bars-replay/v1` through the shim.
- `vendor/makefun_bars.py` is the contest kit shim, copied unchanged from the kit's `sdk/`.
- `.makefun/owner.json` names the payout wallet.

The bot never reads the clock, the network or an unseeded random source. It handles the warmup
bars the harness may prepend, a symbol that misses a bar, and the end of the window, where the
harness flattens every position at the last close.
