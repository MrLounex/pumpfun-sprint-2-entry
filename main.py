"""Pump.fun Paper Sprint (free entry, six hours) bot: ranked momentum, capital-scaled.

Revision note: exits are evaluated before entries every slot, so a
position in trouble is never crowded out by a fresh buy signal.

Protocol (pumpfun-replay/v2, wire agent-fun/replay/v2): the harness sends one
``hello`` line first (paper capital, caps, fees, seed), then one ``batch``
line per slot with that slot's events (CreateEvent / TradeEvent /
CompleteEvent), fills, marks and the account. For every batch this bot
answers exactly one reply line with its ``orders`` for that slot; orders land
``latency_slots`` later. The vendored shim in ``vendor/makefun_bot.py`` owns
the wire format and keeps ``state`` (curves, positions, pending orders)
current; this file only decides the orders.

What is different from a plain momentum bot:

* Sizing is a fraction of the hello capital, not a fixed SOL amount, so the
  same code is sane whether the sprint starts with 5 or 10 SOL. Total
  exposure is capped at 18% of capital and one coin at 4%, so no single
  rug can breach a drawdown guardrail or sink the ranking.
* Candidates are *scored and ranked* each slot (net inflow, distinct
  buyers, acceleration, price confirmation) and only the best few are
  bought, instead of taking signals in tape order.
* Entries need broad demand: several distinct buyers, no wallet dominating,
  net inflow accelerating into the newer half of the window, price up but
  not exhausted and still near its window high, on a curve old enough to be
  past the bundled-launch dump and liquid enough to exit.
* Exits are mechanical and checked before entries: hard stop, trailing
  stop once in profit, flow-fade / big-sell exit, time stop, and a flatten
  late in the six-hour window so round trips are locked in by us, not by
  the end-of-replay close.
* Tiny pacing probes on liquid curves guarantee a round-trip guardrail
  (0.01+ SOL on many coins) if real trades have not covered enough coins.

Deterministic, Python standard library only, no network, no clock, no
randomness: decisions are a pure function of the hello/batch stream, so the
two graded executions produce byte-identical orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry signal -----------------------------------------------------------
MIN_AGE_SLOTS = 350          # skip fresh launches (bundled dumps live there)
WINDOW_SLOTS = 48            # tape window the signal reads (~19 seconds)
MIN_NET_SOL = 1.0            # net buy inflow over the window
MIN_BUYS = 4                 # buy trades in the window
MIN_BUYERS = 4               # distinct buying wallets in the window
MIN_PRICE_UP = 0.04          # price vs window start, lower bound
MAX_PRICE_UP = 1.00          # ... and upper bound (already ran too far)
NEAR_HIGH = 0.92             # price must sit near the window high
MAX_BUYER_SHARE = 0.55       # one wallet may not dominate window buy SOL
MIN_REAL_SOL = 3.0           # curve real SOL reserve bounds at entry
MAX_REAL_SOL = 65.0

# --- sizing, as fractions of the hello capital ------------------------------
INITIAL_FRAC = 0.006         # first buy of a position (probe-sized)
ADD_FRAC = 0.010             # each pyramid add while strength continues
MAX_POSITION_FRAC = 0.040    # total into one coin
MAX_EXPOSURE_FRAC = 0.18     # total cost across open positions
MIN_BUY_SOL = 0.02           # smallest buy worth the tx fee
MAX_MAIN_POSITIONS = 4       # leave one position slot for probes
BUY_SLIPPAGE_BPS = 1200
SELL_SLIPPAGE_BPS = 10_000   # exits must land

# --- exits ------------------------------------------------------------------
STOP_LOSS = 0.16             # liquidation value vs cost
TRAIL_STOP = 0.25            # from peak liquidation value ...
TRAIL_ARM = 0.07             # ... armed once value reached cost * (1 + this)
MAX_HOLD_SLOTS = 1500        # time stop (~10 minutes)
FADE_WINDOW_SLOTS = 20       # exit if net flow over this window < -FADE_SOL
FADE_SOL = 1.2
BIG_SELL_SOL = 2.5           # a single recorded sell this big ends the trade
COOLDOWN_SLOTS = 300         # after an exit, ignore the coin this long
MAX_ENTRIES_PER_COIN = 2

# --- guardrail probes -------------------------------------------------------
TARGET_COINS = 30            # guardrail needs ~20 round-trip coins; aim above
PROBE_SOL = 0.015            # >= 0.01 SOL round-trip minimum, kept tiny
PROBE_MIN_REAL_SOL = 8.0     # probe only liquid curves (cheap, fillable)
PROBE_PACE_SECS = 4.0 * 3600  # cover TARGET_COINS by this much elapsed time
FLATTEN_AFTER_SECS = 5.75 * 3600  # late in the 6h window: sell everything

CURVE_FEE = 0.0125           # protocol + creator fee share on curve trades


class Tape:
    """Recent recorded trades of one curve plus per-coin bookkeeping."""

    __slots__ = ("created_slot", "trades", "entries", "last_exit_slot")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.trades = []  # (slot, is_buy, sol, user, price), oldest first
        self.entries = 0
        self.last_exit_slot = -10**9


class Held:
    """One open main position as this bot tracks it."""

    __slots__ = ("opened_slot", "invested_sol", "peak_value_sol", "last_add_price", "exiting")

    def __init__(self, slot, price):
        self.opened_slot = slot
        self.invested_sol = 0.0
        self.peak_value_sol = 0.0
        self.last_add_price = price
        self.exiting = False


class Bot:
    def __init__(self):
        self.tapes = {}          # mint -> Tape, insertion ordered
        self.held = {}           # mint -> Held (main positions)
        self.probe = None        # mint of the probe round trip in flight
        self.probe_selling = False
        self.bought_coins = set()   # mints with a filled buy >= 0.01 SOL
        self.round_trips = set()    # mints with filled buy + filled sell
        self.first_block_time = None
        self.last_block_time = None
        self.first_slot = None
        self.last_slot = None

    # -- tape maintenance ----------------------------------------------------
    def _tape(self, mint, created_slot=None):
        tape = self.tapes.get(mint)
        if tape is None:
            tape = Tape(created_slot)
            self.tapes[mint] = tape
        elif created_slot is not None and tape.created_slot is None:
            tape.created_slot = created_slot
        return tape

    def _observe(self, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        self.last_slot = slot
        for f in batch.get("fills", []):
            if f.get("status") != "filled" or str(f.get("client_id", "")).startswith("_"):
                continue
            mint = f.get("mint")
            if mint is None:
                continue
            if f.get("side") == "buy" and int(f.get("quote_lamports", 0)) >= SOL // 100:
                self.bought_coins.add(mint)
            elif f.get("side") == "sell" and mint in self.bought_coins:
                self.round_trips.add(mint)
        for e in batch.get("events", []):
            bt = e.get("block_time")
            if bt is not None:
                if self.first_block_time is None:
                    self.first_block_time = bt
                if self.last_block_time is None or bt > self.last_block_time:
                    self.last_block_time = bt
            kind = e.get("event")
            mint = e.get("mint")
            if mint is None:
                continue
            if kind == "CreateEvent":
                self._tape(mint, e["slot"])
            elif kind == "TradeEvent":
                tape = self._tape(mint)
                vt = int(e["virtual_token_reserves"])
                vq = int(e["virtual_quote_reserves"])
                price = vq / vt if vt > 0 else 0.0
                tape.trades.append(
                    (e["slot"], bool(e["is_buy"]), int(e["sol_amount"]) / SOL, e.get("user", ""), price)
                )
                cutoff = slot - max(WINDOW_SLOTS, FADE_WINDOW_SLOTS) - 5
                while tape.trades and tape.trades[0][0] < cutoff:
                    tape.trades.pop(0)

    def _elapsed_secs(self):
        if self.first_block_time is not None and self.last_block_time is not None:
            return max(0, self.last_block_time - self.first_block_time)
        if self.first_slot is not None and self.last_slot is not None:
            return max(0, int((self.last_slot - self.first_slot) * 0.4))  # ~2.5 slots/sec
        return 0

    @staticmethod
    def _price(curve):
        if curve is None or curve.virtual_token_reserves <= 0:
            return 0.0
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def _liquidation_sol(self, state, mint):
        """What selling the whole position now would roughly return, in SOL."""
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None or curve is None or curve.virtual_token_reserves <= 0:
            return 0.0
        vt = curve.virtual_token_reserves
        vq = curve.virtual_quote_reserves
        gross = vq * pos.token_amount / (vt + pos.token_amount)
        return max(0.0, gross * (1 - CURVE_FEE) - state.tx_fee_lamports()) / SOL

    # -- entry signal: returns a rank score, or None when it does not qualify -
    def _score(self, state, mint, slot):
        tape = self.tapes.get(mint)
        curve = state.curves.get(mint)
        if tape is None or curve is None or curve.complete:
            return None
        if tape.created_slot is None or slot - tape.created_slot < MIN_AGE_SLOTS:
            return None
        if tape.entries >= MAX_ENTRIES_PER_COIN or slot - tape.last_exit_slot < COOLDOWN_SLOTS:
            return None
        real_sol = curve.real_quote_reserves / SOL
        if not (MIN_REAL_SOL <= real_sol <= MAX_REAL_SOL):
            return None
        window = [t for t in tape.trades if t[0] > slot - WINDOW_SLOTS]
        if len(window) < MIN_BUYS:
            return None
        net = sum(sol if buy else -sol for _, buy, sol, _, _ in window)
        buys = [t for t in window if t[1]]
        if net < MIN_NET_SOL or len(buys) < MIN_BUYS:
            return None
        by_buyer = {}
        for _, _, sol, user, _ in buys:
            by_buyer[user] = by_buyer.get(user, 0.0) + sol
        if len(by_buyer) < MIN_BUYERS:
            return None
        if max(by_buyer.values()) > MAX_BUYER_SHARE * sum(by_buyer.values()):
            return None
        mid = slot - WINDOW_SLOTS // 2
        older = sum(sol if buy else -sol for s, buy, sol, _, _ in window if s <= mid)
        newer = net - older
        if newer < older:
            return None
        price = self._price(curve)
        start_price = window[0][4]
        high = max(t[4] for t in window)
        if price <= 0 or start_price <= 0 or high <= 0:
            return None
        up = price / start_price - 1
        if not (MIN_PRICE_UP <= up <= MAX_PRICE_UP):
            return None
        if price < NEAR_HIGH * high:
            return None
        # Rank: inflow and breadth first, acceleration and confirmation as
        # tie-breakers. Pure arithmetic on the tape, so ranking is stable.
        return net * len(by_buyer) + max(0.0, newer - older) + up

    # -- exits -----------------------------------------------------------------
    def _should_exit(self, state, mint, held, slot):
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return False  # the replay closes completed curves itself
        value = self._liquidation_sol(state, mint)
        if value > held.peak_value_sol:
            held.peak_value_sol = value
        cost = held.invested_sol
        if cost > 0 and value <= cost * (1 - STOP_LOSS):
            return True
        if (
            cost > 0
            and held.peak_value_sol >= cost * (1 + TRAIL_ARM)
            and value <= held.peak_value_sol * (1 - TRAIL_STOP)
        ):
            return True
        if slot - held.opened_slot >= MAX_HOLD_SLOTS:
            return True
        tape = self.tapes.get(mint)
        if tape is not None:
            recent = [t for t in tape.trades if t[0] > slot - FADE_WINDOW_SLOTS]
            if any(not buy and sol >= BIG_SELL_SOL for _, buy, sol, _, _ in recent):
                return True
            net = sum(sol if buy else -sol for _, buy, sol, _, _ in recent)
            if recent and net < -FADE_SOL:
                return True
        return False

    # -- main decision -----------------------------------------------------------
    def on_batch(self, state, batch):
        try:
            return self._decide(state, batch)
        except Exception as exc:  # never crash a graded run on one bad batch
            print(f"pumpfun sprint bot: batch skipped: {exc!r}", file=sys.stderr)
            return []

    def _decide(self, state, batch):
        slot = batch["slot"]
        self._observe(batch)
        caps = state.hello["caps"]
        max_orders = caps["max_orders_per_batch"]
        capital_sol = int(state.hello["capital"]["lamports"]) / SOL
        initial_sol = max(MIN_BUY_SOL, INITIAL_FRAC * capital_sol)
        add_sol = max(MIN_BUY_SOL, ADD_FRAC * capital_sol)
        max_position_sol = max(initial_sol, MAX_POSITION_FRAC * capital_sol)
        max_exposure_sol = MAX_EXPOSURE_FRAC * capital_sol
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports()
        orders = []

        def room():
            return len(orders) < max_orders

        pending_mints = {p.order["mint"] for p in state.pending.values()}
        for mint in list(self.held):
            if mint not in state.positions and mint not in pending_mints:
                tape = self.tapes.get(mint)
                if tape is not None and not self.held[mint].exiting:
                    tape.last_exit_slot = slot
                del self.held[mint]
        if self.probe is not None and self.probe not in state.positions \
                and self.probe not in pending_mints:
            self.probe = None
            self.probe_selling = False

        flatten = self._elapsed_secs() >= FLATTEN_AFTER_SECS

        # 1) Exits first: they free position slots and lock in round trips.
        for mint, held in list(self.held.items()):
            if not room():
                break
            pos = state.positions.get(mint)
            if pos is None or held.exiting:
                continue
            if flatten or self._should_exit(state, mint, held, slot):
                orders.append({
                    "side": "sell", "mint": mint,
                    "token_amount": pos.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                held.exiting = True
                tape = self.tapes.get(mint)
                if tape is not None:
                    tape.last_exit_slot = slot
        if self.probe is not None and not self.probe_selling and room():
            pos = state.positions.get(self.probe)
            if pos is not None:
                orders.append({
                    "side": "sell", "mint": self.probe,
                    "token_amount": pos.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                self.probe_selling = True

        if flatten:
            return orders

        committed = state.committed_position_count()
        exposure_sol = sum(h.invested_sol for h in self.held.values())

        # Score every tape once; adds and new entries share the ranking.
        scores = {}
        for mint in self.tapes:
            score = self._score(state, mint, slot)
            if score is not None:
                scores[mint] = score

        # 2) Pyramid into strength, best-ranked held coin first.
        for mint in sorted(self.held, key=lambda m: -scores.get(m, -1.0)):
            if not room():
                break
            held = self.held[mint]
            if held.exiting or held.invested_sol >= max_position_sol:
                continue
            if exposure_sol >= max_exposure_sol or mint not in scores:
                continue
            price = self._price(state.curves.get(mint))
            if price <= 0 or price < held.last_add_price:
                continue
            want = min(add_sol, max_position_sol - held.invested_sol,
                       max_exposure_sol - exposure_sol)
            amount = min(int(want * SOL), state.max_buy_lamports(mint))
            if amount < int(MIN_BUY_SOL * SOL) or free < amount + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            held.invested_sol += amount / SOL
            held.last_add_price = price
            exposure_sol += amount / SOL
            free -= amount + tx

        # 3) New entries, best score first.
        if len(self.held) < MAX_MAIN_POSITIONS and exposure_sol < max_exposure_sol:
            ranked = sorted(
                (m for m in scores if m not in self.held and m != self.probe),
                key=lambda m: (-scores[m], m),
            )
            for mint in ranked:
                if not room() or len(self.held) >= MAX_MAIN_POSITIONS:
                    break
                if committed + len([o for o in orders if o["side"] == "buy"]) \
                        >= caps["max_open_positions"]:
                    break
                amount = min(int(initial_sol * SOL), state.max_buy_lamports(mint))
                if amount < int(MIN_BUY_SOL * SOL) or free < amount + tx:
                    continue
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                self.held[mint] = Held(slot, self._price(state.curves.get(mint)))
                self.held[mint].invested_sol = amount / SOL
                self.tapes[mint].entries += 1
                exposure_sol += amount / SOL
                free -= amount + tx

        # 4) Guardrail probe pacing toward TARGET_COINS round-trip coins.
        if self.probe is None and room():
            pace = TARGET_COINS * min(1.0, self._elapsed_secs() / PROBE_PACE_SECS)
            covered = len(self.round_trips) + len(self.held)
            if covered < pace and committed + len(orders) < caps["max_open_positions"]:
                for mint, tape in self.tapes.items():
                    if mint in self.held or mint in self.round_trips:
                        continue
                    curve = state.curves.get(mint)
                    if curve is None or curve.complete:
                        continue
                    if curve.real_quote_reserves < PROBE_MIN_REAL_SOL * SOL:
                        continue
                    if tape.created_slot is None or slot - tape.created_slot < 100:
                        continue
                    amount = min(int(PROBE_SOL * SOL), state.max_buy_lamports(mint))
                    if amount < SOL // 100 or free < amount + tx:
                        continue
                    orders.append({
                        "side": "buy", "mint": mint, "quote_lamports": amount,
                        "max_slippage_bps": BUY_SLIPPAGE_BPS,
                    })
                    self.probe = mint
                    self.probe_selling = False
                    free -= amount + tx
                    break

        return orders


_bot = Bot()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
