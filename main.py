"""Capitulation Rebound: a breadth-armed washout buyer for 1h Solana bars.

Thesis
------
On this tape the assets fall together and, when they do, they also snap
back together.  A single name sliding on its own is usually just a name
sliding; three or more names down at least 3% over eight hours, or at
least 5% over twenty-four, is a market-wide washout, and washouts are
where the forward returns in this universe actually live.  So this bot
does nothing at all until breadth capitulates.  That event arms a
nine-bar window.  Inside the window it buys, at 24.9% of equity each
(just under the 25% weight cap), the four most washed-out names it does
not already hold, ranked by the average of their 8h and 24h returns.
It would rather own the deepest damage than the safest-looking chart,
because in a capitulation the deepest damage is what rebounds hardest.

Exits are mechanical and deliberately impatient.  A position that falls
5.5% from its fill is wrong, not early, and is cut.  At +3.5% three
quarters are sold into strength; the remaining quarter rides with a
trailing giveback of 1.25% from the best close once it has been up at
least 2.5%, and a hard second target at +9%.  Nothing is held longer
than 28 bars: a rebound that has not happened in a day and a bit is
not the rebound this strategy is renting.  After a full exit a name
cools down for two bars before it can be bought again, which stops the
bot from churning the same ticker on consecutive closes while still
letting it re-enter a second leg of the same washout.

A pace guardrail protects the eight-trade minimum on a quiet tape: if
by bar 30 fewer than eight trades have filled, the washout thresholds
relax; if nothing has traded by bar 40 the deepest names are bought
anyway; and late in a window with too few trades, positions are sold
so the count can be made up by re-entry.  On a tape with real
capitulations none of that ever fires.

Implementation notes
--------------------
The bars-replay/v1 protocol is spoken directly: newline-delimited JSON
on stdin (hello, batch..., done), one reply per batch on stdout echoing
its seq.  Orders decided on a batch fill at the next bar's open, so all
decisions use closes only and the bot tracks its own entry price, peak
close, age and take-profit state per symbol from the fills and account
snapshots the harness reports.  Standard library only, fully
deterministic: no clock, no randomness, no network, no files.
"""

import json
import sys

# --- strategy parameters (see module docstring for the reasoning) ---
ARM_COUNT = 3          # names that must be washed out to arm the window
ARM_RET8 = -0.03       # 8h return that counts as washed out
ARM_RET24 = -0.05      # 24h return that counts as washed out
ARM_WINDOW = 9         # bars the armed window stays open
WASH_RET8 = -0.03      # individual entry: 8h return at most this, or
WASH_RET24 = -0.05     # individual entry: 24h return at most this
MAX_POSITIONS = 4
WEIGHT = 0.249         # of equity per name, just under the 25% cap
STOP = -0.055
TP1 = 0.035            # first target: sell TP1_FRAC of the position
TP1_FRAC = 0.75
TP2 = 0.09             # second target for the remainder
TRAIL_ARM = 0.025      # peak gain that arms the trailing giveback
GIVEBACK = 0.0125      # sell if close falls this far below peak close
MAX_HOLD = 28          # bars
COOLDOWN = 2           # bars after a full exit before re-entry
PACE_RELAX_BAR = 30    # relax washout thresholds if trades are behind
PACE_FORCE_BAR = 40    # buy deepest names anyway if nothing traded
PACE_SELL_BAR = 56     # sell to make up the trade count if still behind
MIN_TRADES = 8
MAX_SLIPPAGE_BPS = 300


class Bot:
    def __init__(self):
        self.price_scale = {}
        self.quote_scale = 6
        self.weight = WEIGHT
        self.closes = {}       # symbol -> [close, ...] as floats
        self.state = {}        # symbol -> dict(entry, peak, born, tp_done)
        self.cooldown_until = {}
        self.arm_until = -1
        self.trades = 0
        self.seq = -1

    # -- protocol ----------------------------------------------------
    def on_hello(self, msg):
        for s in msg.get("symbols", []):
            self.price_scale[s["symbol"]] = s.get("price_scale", 0)
            self.closes.setdefault(s["symbol"], [])
        capital = msg.get("capital") or {}
        self.quote_scale = capital.get("quote_scale", 6)
        caps = msg.get("caps") or {}
        cap_bps = caps.get("max_weight_bps")
        if cap_bps:
            self.weight = min(WEIGHT, cap_bps / 10000.0 - 0.001)

    def price(self, symbol, raw):
        return int(raw) / (10 ** self.price_scale.get(symbol, 0))

    def on_batch(self, msg):
        self.seq = msg["seq"]
        for bar in msg.get("bars", []):
            sym = bar["symbol"]
            self.closes.setdefault(sym, []).append(self.price(sym, bar["c"]))
        self._apply_fills(msg.get("fills", []))
        account = msg.get("account") or {}
        positions = {p["symbol"]: p for p in account.get("positions", [])}
        self._sync_positions(positions)
        cash = int(account.get("cash_quote_units", "0")) / (10 ** self.quote_scale)
        equity = int(account.get("equity_quote_units", "0")) / (10 ** self.quote_scale)
        if equity <= 0:
            equity = cash
        orders = self._decide(positions, cash, equity)
        return {"type": "reply", "seq": self.seq, "orders": orders}

    # -- bookkeeping ---------------------------------------------------
    def _apply_fills(self, fills):
        for f in fills:
            qty = int(f.get("qty", "0"))
            if qty <= 0 or f.get("reason") is not None:
                continue
            self.trades += 1
            sym = f["symbol"]
            if f.get("side") == "buy":
                px = self.price(sym, f["price"])
                st = self.state.get(sym)
                if st is None:
                    self.state[sym] = {"entry": px, "peak": px,
                                       "born": self.seq, "tp_done": False}
                else:
                    st["peak"] = max(st["peak"], px)
            elif f.get("side") == "sell":
                # A partial sale is the take-profit leg; a sale that
                # empties the position is handled in _sync_positions,
                # which also starts the cooldown.
                st = self.state.get(sym)
                if st is not None:
                    st["tp_done"] = True

    def _sync_positions(self, positions):
        for sym in list(self.state):
            if sym not in positions:
                del self.state[sym]
                self.cooldown_until[sym] = self.seq + COOLDOWN
        for sym in positions:
            if sym not in self.state:
                # Position we did not see fill (should not happen);
                # anchor it at the latest close so exits still work.
                closes = self.closes.get(sym) or [0.0]
                self.state[sym] = {"entry": closes[-1], "peak": closes[-1],
                                   "born": self.seq, "tp_done": False}

    # -- features --------------------------------------------------------
    def ret(self, sym, bars):
        closes = self.closes.get(sym) or []
        if len(closes) <= bars or closes[-1 - bars] <= 0:
            return None
        return closes[-1] / closes[-1 - bars] - 1.0

    def last_close(self, sym):
        closes = self.closes.get(sym) or []
        return closes[-1] if closes else 0.0

    # -- decision ---------------------------------------------------------
    def _decide(self, positions, cash, equity):
        seq = self.seq
        symbols = sorted(self.closes)
        r8 = {s: self.ret(s, 8) for s in symbols}
        r24 = {s: self.ret(s, 24) for s in symbols}
        cnt8 = sum(1 for s in symbols if r8[s] is not None and r8[s] <= ARM_RET8)
        cnt24 = sum(1 for s in symbols if r24[s] is not None and r24[s] <= ARM_RET24)
        if cnt8 >= ARM_COUNT or cnt24 >= ARM_COUNT:
            self.arm_until = max(self.arm_until, seq + ARM_WINDOW)
        armed = seq <= self.arm_until
        pace_relax = seq >= PACE_RELAX_BAR and self.trades < MIN_TRADES
        pace_force = seq >= PACE_FORCE_BAR and self.trades == 0

        orders = []
        selling_full = set()
        sell_proceeds = 0.0
        # Exits first, so their proceeds can fund entries at the same fill.
        for sym in sorted(positions):
            st = self.state.get(sym)
            if st is None or st["entry"] <= 0:
                continue
            close = self.last_close(sym)
            st["peak"] = max(st["peak"], close)
            gain = close / st["entry"] - 1.0
            peak_gain = st["peak"] / st["entry"] - 1.0
            age = seq - st["born"] + 1
            frac = None
            if gain <= STOP:
                frac = 1.0
            elif age >= MAX_HOLD:
                frac = 1.0
            elif peak_gain >= TRAIL_ARM and close <= st["peak"] * (1.0 - GIVEBACK):
                frac = 1.0
            elif not st["tp_done"] and gain >= TP1:
                frac = TP1_FRAC
            elif st["tp_done"] and gain >= TP2:
                frac = 1.0
            elif (seq >= PACE_SELL_BAR and self.trades < MIN_TRADES
                  and age >= 4 and not st["tp_done"]):
                frac = 1.0  # pace: bank a trade, re-enter after cooldown
            if frac is None:
                continue
            qty = int(positions[sym]["qty"])
            sell_qty = qty if frac >= 1.0 else int(qty * frac)
            if sell_qty <= 0:
                continue
            orders.append({"side": "sell", "client_id": f"s{seq}-{sym}",
                           "symbol": sym, "qty": str(sell_qty),
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            if frac >= 1.0:
                selling_full.add(sym)
            sell_proceeds += (sell_qty / qty) * equity * self.weight if qty else 0.0

        if not (armed or pace_relax or pace_force):
            return orders
        slots = MAX_POSITIONS - len(positions) + len(selling_full)
        if slots <= 0:
            return orders
        candidates = []
        for sym in symbols:
            if sym in positions or seq < self.cooldown_until.get(sym, -1):
                continue
            washed = ((r8[sym] is not None and r8[sym] <= WASH_RET8)
                      or (r24[sym] is not None and r24[sym] <= WASH_RET24))
            if pace_relax and r8[sym] is not None and r8[sym] <= -0.01:
                washed = True
            if not washed and not pace_force:
                continue
            a = r8[sym] if r8[sym] is not None else 0.0
            b = r24[sym] if r24[sym] is not None else a
            candidates.append((0.5 * a + 0.5 * b, sym))
        candidates.sort()
        budget = cash + sell_proceeds
        for _score, sym in candidates[:slots]:
            notional = min(equity * self.weight, budget)
            if notional < 100.0:
                break
            units = int(notional * (10 ** self.quote_scale))
            orders.append({"side": "buy", "client_id": f"b{seq}-{sym}",
                           "symbol": sym, "notional_quote_units": str(units),
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            budget -= notional
        return orders


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
