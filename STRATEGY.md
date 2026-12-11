# Strategy: ranked momentum, capital-scaled sizing, mechanical exits

## Why this shape

On pump.fun most bonding curves die. Fresh launches are dominated by
bundled wallets that dump into the first buyers, and a curve with one big
buyer is usually that buyer's exit liquidity. The edge available to a
replay bot is not prediction; it is selectivity plus loss control: only
join moves that already show broad, accelerating demand from many wallets,
keep false starts tiny, add size only while the move continues, and leave
mechanically when it stops. Ranking matters too: several curves can pass
the signal in the same slot, and taking them in tape order wastes the few
position slots on whichever happened to be created first.

## Entry signal (all must hold, then candidates are ranked)

- **Mature curve**: at least 350 slots since its CreateEvent, so the
  bundled-launch dump window has passed.
- **Liquid but not finished**: real SOL reserve between 3 and 65 SOL —
  enough depth for the per-order reserve cap to allow real size, not so
  far along that the curve is about to complete.
- **Broad demand** over the last 48 slots: net buy inflow at least
  1.0 SOL, at least 4 buy trades from at least 4 distinct wallets, and no
  single wallet above 55% of the window's buy SOL.
- **Accelerating**: net inflow in the newer half of the window is at
  least the older half's.
- **Price confirming, not exhausted**: price up 4–100% versus the window
  start and sitting within 8% of the window high.
- **Rank**: score = net inflow × distinct buyers + acceleration +
  price rise; new entries and pyramid adds take the best scores first.

## Sizing (fractions of the hello capital)

The sprint's starting paper balance is read from the hello line, never
assumed. First buy 0.6% of capital, pyramid adds of 1.0% while the signal
still holds and price has not slipped below the last add, at most 4.0% of
capital in one coin, at most 18% total exposure, at most 4 main
positions (one slot stays free for guardrail probes). No single rug can
breach a drawdown guardrail, and a false start costs a fraction of a
percent.

## Exits (first one that fires sells the whole position)

- Hard stop: liquidation value 16% below cost.
- Trailing stop: 25% below the peak liquidation value, armed once the
  position has been up 7%.
- Flow fade: net outflow over the last 20 slots exceeds 1.2 SOL, or any
  single recorded sell of 2.5+ SOL lands.
- Time stop: 1500 slots (~10 minutes) held.
- Late window: after 5.75 hours elapsed everything is sold, locking in
  round trips instead of relying on the end-of-replay flatten.

After an exit the coin is ignored for 300 slots and may be re-entered at
most twice in total.

## Guardrail probes

If the round-trip bar (a 0.01+ SOL round trip on many coins) is not
already covered by real trades, the bot paces toward 30 round-trip coins
over the first 4 hours: whenever coverage lags, it opens one 0.015 SOL
probe on a liquid curve and sells it as soon as the buy lands. Each probe
costs roughly the two curve fees plus two tx fees, cheap insurance
against ranking below every qualifying entry.

## Determinism and safety

Decisions are a pure function of the hello/batch stream: no clock, no
randomness, no network, standard library only, iteration over
insertion-ordered dicts and explicit sorts only. A malformed batch is
skipped (empty orders) instead of crashing the run. Sell orders use wide
slippage so exits land; buy orders cap slippage at 1200 bps so a price
that ran away during the order latency is refused rather than chased.

## Local validation

Syntax-checked and exercised locally against a synthetic hello/batch
stream (mature curve, broad accelerating buys) to confirm it emits a
capital-scaled buy order in the right shape and stays silent on an empty
tape. Full replay grading needs the official kit, which is run only with
the owner's explicit permission.
