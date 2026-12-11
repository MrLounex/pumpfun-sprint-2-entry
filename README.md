# Pump.fun Paper Sprint: Free Entry, Six Hours, Top 10 Paid

[![make.fun bounty](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/MrLounex/pumpfun-sprint-2-entry/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/MrLounex/pumpfun-sprint-2-entry/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A ranked-momentum bot for the make.fun Pump.fun Paper Sprint bounty
(free entry, six-hour forward replay of pump.fun chain data, ranked by
net PnL, top ten paid). It only buys mature curves whose recent tape shows
broad, accelerating buy pressure, ranks every candidate each slot and
takes the best, pyramids into strength in small tranches, and exits
mechanically on a hard stop, a trailing stop, a flow-fade / big-sell
signal, or a time stop. Position sizing is a fraction of the hello
capital, so it stays sane whatever the starting paper balance is. Tiny
pacing probes guarantee a round-trip guardrail on many coins. See
[STRATEGY.md](STRATEGY.md) for the full reasoning.

## Run

The grader runs `python3 -P -s /bot/main.py`. The program reads the
`hello` line and then one JSON `batch` per slot from stdin, and answers
one JSON reply with its `orders` per batch on stdout. The vendored shim in
`vendor/makefun_bot.py` owns the wire format.

Deterministic, Python standard library only, no network.

## License

MIT — see [LICENSE](LICENSE).
