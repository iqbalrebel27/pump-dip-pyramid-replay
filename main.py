#!/usr/bin/env python3
"""Crowd-confirmed dip pyramid with earned size and layered harvest.

agent-fun/replay/v2 paper bot. Reads hello/batch/done JSON lines on stdin,
answers every batch with one reply line. Deterministic, stdlib only.

Idea, in one breath: most fresh curves die, so never buy a launch tick.
Wait until a broad crowd (many distinct buyers, no dominant wallet, no
wallet recycled across many fresh mints) has proven demand, then buy the
first real pullback from the peak while that crowd is still net-buying --
a dip the crowd is absorbing, not a collapse. Pyramid only into further
absorbed dips or confirmed strength, in tranches that grow only after
round trips have been banked (earned / progressive sizing). Harvest in
layers on the way up, and leave instantly on a reserve shock, a whale
sell, completion, or a drawdown-brake trigger.
"""
import json
import sys
from collections import deque

LAM = 1_000_000_000
MIN_RT = 10_000_000  # 0.01 SOL round-trip guardrail floor


def ai(v, d=0):
    try:
        if v is None or isinstance(v, bool):
            return d
        return int(v)
    except Exception:
        try:
            return int(float(v))
        except Exception:
            return d


def fi(d, keys, default=0):
    for k in keys:
        if d.get(k) is not None:
            return ai(d[k], default)
    return default


class Coin:
    __slots__ = ("mint", "born", "seen", "creator", "reserve", "vq", "vt",
                 "price", "peak_res", "peak_px", "buyers", "sellers",
                 "buy_sol", "sell_sol", "trades", "flow", "px_hist",
                 "done", "whale_slot", "tries", "last_out", "created")

    def __init__(self, mint, slot):
        self.mint = mint
        self.born = slot
        self.seen = slot
        self.creator = None
        self.reserve = 0
        self.vq = 0
        self.vt = 0
        self.price = 0.0
        self.peak_res = 0
        self.peak_px = 0.0
        self.buyers = {}
        self.sellers = set()
        self.buy_sol = 0
        self.sell_sol = 0
        self.trades = 0
        self.flow = deque()
        self.px_hist = deque()
        self.done = False
        self.whale_slot = -10 ** 9
        self.tries = 0
        self.last_out = -10 ** 9
        self.created = False

    def mark(self, reserve, vq, vt, slot):
        if reserve > 0 or not self.reserve:
            self.reserve = reserve
        if vq > 0:
            self.vq = vq
        if vt > 0:
            self.vt = vt
        if self.vq > 0 and self.vt > 0:
            self.price = self.vq / self.vt
            self.peak_px = max(self.peak_px, self.price)
        self.peak_res = max(self.peak_res, self.reserve)
        self.seen = max(self.seen, slot)
        if self.price > 0 and (not self.px_hist or slot - self.px_hist[-1][0] >= 6):
            self.px_hist.append((slot, self.price))
            while len(self.px_hist) > 500:
                self.px_hist.popleft()

    def window(self, slot, span):
        buy = sell = 0
        buyers, sellers = set(), set()
        for s, amt, user, is_buy in reversed(self.flow):
            if slot - s > span:
                break
            if is_buy:
                buy += amt
                if user:
                    buyers.add(user)
            else:
                sell += amt
                if user:
                    sellers.add(user)
        return buy, sell, buyers, sellers

    def px_ago(self, slot, span):
        target, best = slot - span, None
        for s, p in self.px_hist:
            if s <= target:
                best = p
            else:
                break
        return best


class Bot:
    def __init__(self):
        self.capital = 10 * LAM
        self.max_pos = 5
        self.max_orders = 16
        self.max_bps = 100
        self.coins = {}
        self.wallet_mints = {}
        self.pending = {}          # mint -> (slot, side)
        self.state = {}            # mint -> position bookkeeping
        self.bought = {}
        self.sold = set()
        self.cash = self.capital
        self.positions = {}        # mint -> (tokens, cost)
        self.peak_eq = float(self.capital)
        self.realised = 0
        self.n = 0
        self.first_slot = None
        self.first_ts = None
        self.last_ts = None
        self.batches = 0
        self.braked = False
        self.last_scan = -10 ** 9

    # ---------------- input ----------------
    def on_hello(self, m):
        cap = m.get("capital") or {}
        if isinstance(cap, dict) and ai(cap.get("lamports")) > 0:
            self.capital = ai(cap.get("lamports"))
            self.cash = self.capital
            self.peak_eq = float(self.capital)
        caps = m.get("caps") or {}
        if isinstance(caps, dict):
            self.max_pos = max(1, ai(caps.get("max_open_positions"), 5))
            self.max_orders = max(1, ai(caps.get("max_orders_per_batch"), 16))
            self.max_bps = max(1, ai(caps.get("max_order_bps_of_real_reserve"), 100))

    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def on_event(self, ev, bslot):
        if not isinstance(ev, dict):
            return
        mint = ev.get("mint")
        if not isinstance(mint, str) or not mint:
            return
        slot = ai(ev.get("slot"), bslot)
        kind = ev.get("event") or ev.get("type") or ""
        ts = ai(ev.get("timestamp"))
        if ts > 0:
            self.first_ts = ts if self.first_ts is None else min(self.first_ts, ts)
            self.last_ts = ts if self.last_ts is None else max(self.last_ts, ts)
        c = self.coin(mint, slot)
        vq = fi(ev, ("virtual_quote_reserves", "virtual_sol_reserves"))
        vt = fi(ev, ("virtual_token_reserves",))
        if kind == "CreateEvent":
            c.created = True
            c.creator = ev.get("creator") or ev.get("user")
            c.mark(0, vq, vt, slot)
        elif kind == "CompleteEvent":
            c.done = True
            c.seen = max(c.seen, slot)
        elif kind == "TradeEvent":
            amt = fi(ev, ("quote_amount", "sol_amount"))
            is_buy = bool(ev.get("is_buy"))
            user = ev.get("user")
            reserve = fi(ev, ("real_quote_reserves", "real_sol_reserves"))
            c.mark(reserve, vq, vt, slot)
            if ev.get("creator"):
                c.creator = ev.get("creator")
            c.trades += 1
            c.flow.append((slot, amt, user, is_buy))
            while len(c.flow) > 700:
                c.flow.popleft()
            if is_buy:
                c.buy_sol += amt
                if isinstance(user, str):
                    c.buyers[user] = c.buyers.get(user, 0) + amt
                    dq = self.wallet_mints.setdefault(user, deque())
                    dq.append((slot, mint))
                    while len(dq) > 40:
                        dq.popleft()
            else:
                c.sell_sol += amt
                if isinstance(user, str):
                    c.sellers.add(user)
                if reserve > 0 and amt >= 0.07 * reserve:
                    c.whale_slot = slot
        else:
            reserve = fi(ev, ("real_quote_reserves", "real_sol_reserves"))
            if reserve:
                c.mark(reserve, vq, vt, slot)

    def on_mark(self, mk, bslot):
        if not isinstance(mk, dict) or not isinstance(mk.get("mint"), str):
            return
        c = self.coin(mk["mint"], bslot)
        c.mark(fi(mk, ("real_quote_reserves", "real_sol_reserves")),
               fi(mk, ("virtual_quote_reserves", "virtual_sol_reserves")),
               fi(mk, ("virtual_token_reserves",)),
               ai(mk.get("slot"), bslot))

    def fresh_state(self, slot):
        return {"entry": slot, "peak_px": 0.0, "peak_res": 0, "adds": 0,
                "last_add": -10 ** 9, "harvested": 0, "last_px": 0.0}

    def on_fill(self, f):
        if not isinstance(f, dict) or not isinstance(f.get("mint"), str):
            return
        mint = f["mint"]
        if f.get("status") == "filled":
            q = ai(f.get("quote_lamports"))
            if f.get("side") == "buy":
                self.bought[mint] = self.bought.get(mint, 0) + q
                st = self.state.setdefault(mint, self.fresh_state(ai(f.get("slot"))))
                st["entry"] = min(st["entry"], ai(f.get("slot")))
            elif f.get("side") == "sell":
                self.sold.add(mint)
                amt, cost = self.positions.get(mint, (0, 0))
                tok = ai(f.get("token_amount"))
                if amt > 0 and tok > 0:
                    self.realised += q - int(cost * min(1.0, tok / amt))
                c = self.coins.get(mint)
                if c:
                    c.last_out = ai(f.get("slot"))
        pend = self.pending.get(mint)
        if pend and pend[1] == f.get("side"):
            del self.pending[mint]

    def on_account(self, acc):
        if not isinstance(acc, dict):
            return
        self.cash = ai(acc.get("cash_lamports"), self.cash)
        pos = {}
        for p in acc.get("positions") or []:
            if isinstance(p, dict) and isinstance(p.get("mint"), str):
                amt = ai(p.get("token_amount"))
                if amt > 0:
                    pos[p["mint"]] = (amt, ai(p.get("cost_lamports")))
        self.positions = pos
        for mint in list(self.state):
            if mint not in pos and mint not in self.pending:
                del self.state[mint]

    # ---------------- helpers ----------------
    def equity(self):
        total = float(self.cash)
        for mint, (amt, cost) in self.positions.items():
            c = self.coins.get(mint)
            total += amt * c.price * 0.985 if (c and c.price > 0) else cost
        return total

    def round_trips(self):
        return sum(1 for m, q in self.bought.items() if q >= MIN_RT and m in self.sold)

    def recycled_fraction(self, c, slot):
        """Share of buyers who also bought >=4 other fresh mints recently."""
        if not c.buyers:
            return 1.0
        bad = 0
        for user in c.buyers:
            dq = self.wallet_mints.get(user)
            if dq and len({m for s, m in dq if m != c.mint and slot - s <= 2000}) >= 4:
                bad += 1
        return bad / len(c.buyers)

    def oid(self, tag):
        self.n += 1
        return "%s-%d" % (tag, self.n)

    def buy(self, mint, lamports, slot):
        self.pending[mint] = (slot, "buy")
        return {"side": "buy", "client_id": self.oid("b"), "mint": mint,
                "quote_lamports": str(int(lamports)), "max_slippage_bps": 1200}

    def sell(self, mint, tokens, slot):
        self.pending[mint] = (slot, "sell")
        return {"side": "sell", "client_id": self.oid("s"), "mint": mint,
                "token_amount": str(int(tokens)), "max_slippage_bps": 3000}

    def earned_scale(self):
        """Progressive ramp: size is earned by banked round trips + PnL."""
        rt = self.round_trips()
        scale = 0.80 + min(0.65, rt * 0.032)
        if self.realised > 0.25 * LAM:
            scale += 0.20
        elif self.realised < -0.25 * LAM:
            scale -= 0.25
        return max(0.45, min(1.65, scale))

    def tranche(self, c, target_sol, governor):
        cap = c.reserve * (self.max_bps / 10000.0) * 0.92
        want = target_sol * LAM * self.earned_scale() * governor
        return int(min(want, cap, max(0, self.cash - 150_000_000)))

    # ---------------- decisions ----------------
    def decide(self, slot):
        orders = []
        self.batches += 1
        for mint in list(self.pending):
            if slot - self.pending[mint][0] > 30:
                del self.pending[mint]
        eq = self.equity()
        self.peak_eq = max(self.peak_eq, eq)
        dd = max(0.0, 1.0 - eq / self.peak_eq) if self.peak_eq > 0 else 0.0
        if dd > 0.28:
            self.braked = True
        elif dd < 0.11:
            self.braked = False
        governor = 0.5 if dd > 0.16 else 1.0
        closing = bool(self.first_ts and self.last_ts
                       and self.last_ts - self.first_ts >= 20700)
        if self.first_slot is not None and slot - self.first_slot >= 51500:
            closing = True

        # ---- exits first, always ----
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            amt, cost = self.positions[mint]
            c = self.coins.get(mint)
            st = self.state.setdefault(mint, self.fresh_state(slot))
            if c:
                st["peak_px"] = max(st["peak_px"], c.price)
                st["peak_res"] = max(st["peak_res"], c.reserve)
            pend = self.pending.get(mint)
            if pend and pend[1] == "sell" and slot - pend[0] <= 12:
                continue
            value = amt * c.price if (c and c.price > 0) else float(cost)
            pnl = value / cost - 1.0 if cost > 0 else 0.0
            held = slot - st["entry"]
            res_sol = c.reserve / LAM if c else 0.0
            frac = 0.0
            if closing or (c and c.done) or res_sol >= 76.0:
                frac = 1.0                       # window end / complete / door
            elif c and st["peak_res"] > 0 and c.reserve < 0.85 * st["peak_res"]:
                frac = 1.0                       # reserve-shock trapdoor
            elif c and slot - c.whale_slot <= 6 and pnl < 0.45:
                frac = 1.0                       # whale sell: leave first
            elif pnl <= -0.17:
                frac = 1.0                       # hard stop
            elif pnl >= 1.55:
                frac = 1.0                       # final harvest layer
            elif pnl >= 0.95 and st["harvested"] < 2:
                frac, st["harvested"] = 0.5, 2   # harvest layer 2
            elif pnl >= 0.45 and st["harvested"] < 1:
                frac, st["harvested"] = 0.30, 1  # harvest layer 1, ride rest
            elif st["peak_px"] > 0 and c and c.price > 0 and pnl > 0.08 \
                    and c.price < 0.73 * st["peak_px"]:
                frac = 1.0                       # trailing stop
            elif held > 6500 or (held > 3000 and pnl < 0.08):
                frac = 1.0                       # time stop: recycle the slot
            elif c and slot - c.seen > 1500 and held > 300:
                frac = 1.0                       # dead coin
            elif c and held > 120:
                b, s, _, sellers = c.window(slot, 250)
                if s - b > 0.6 * LAM and len(sellers) >= 4 and pnl < 0.3:
                    frac = 1.0                   # crowd flipped to selling
            if frac > 0:
                qty = amt if frac >= 1.0 else max(1, int(amt * frac))
                orders.append(self.sell(mint, qty, slot))

        if closing or self.braked:
            return orders[:self.max_orders]

        # ---- dip-pyramid adds: lower tranche only if crowd still absorbs ----
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            amt, cost = self.positions[mint]
            c = self.coins.get(mint)
            st = self.state.get(mint)
            if not c or not st or c.done or mint in self.pending:
                continue
            if st["adds"] >= 3 or slot - st["last_add"] < 150 or cost > 1.25 * LAM:
                continue
            res_sol = c.reserve / LAM
            if res_sol < 3.5 or res_sol > 70.0 or c.price <= 0 or cost <= 0:
                continue
            if c.peak_res > 0 and c.reserve < 0.80 * c.peak_res:
                continue                         # collapse, not a dip
            avg_px = cost / amt if amt > 0 else 0.0
            value = amt * c.price
            pnl = value / cost - 1.0
            dip_add = avg_px > 0 and c.price <= 0.88 * avg_px and pnl > -0.30
            strength_add = pnl >= 0.20
            if not (dip_add or strength_add):
                continue
            b, s, buyers, _ = c.window(slot, 300)
            if b - s < 0.15 * LAM or len(buyers) < 4:
                continue
            size = self.tranche(c, 0.38 if dip_add else 0.30, governor)
            if size >= MIN_RT:
                st["adds"] += 1
                st["last_add"] = slot
                orders.append(self.buy(mint, size, slot))

        # ---- fresh entries: crowd-confirmed dip first, momentum second ----
        free = self.max_pos - len(self.positions) - \
            sum(1 for _, side in self.pending.values() if side == "buy")
        if free <= 0 or len(orders) >= self.max_orders:
            return orders[:self.max_orders]
        if slot - self.last_scan < 8:
            return orders[:self.max_orders]
        self.last_scan = slot
        selective = self.round_trips() >= 26 and len(self.bought) >= 26
        cands = []
        for mint, c in self.coins.items():
            if mint in self.positions or mint in self.pending or c.done:
                continue
            if c.tries >= 2 or slot - c.last_out < 2500:
                continue
            res_sol = c.reserve / LAM
            if res_sol < 2.5 or res_sol > 72.0:
                continue
            if slot - c.born < 15 or slot - c.seen > 400:
                continue
            if c.peak_res > 0 and c.reserve < 0.82 * c.peak_res:
                continue                         # reserve already bleeding
            lane_b = res_sol >= 45.0
            if len(c.buyers) < (24 if lane_b else 11) or c.trades < 16:
                continue
            b, s, buyers, _ = c.window(slot, 350)
            if len(buyers) < (8 if lane_b else 5):
                continue
            if b - s < (0.45 if lane_b else 0.25) * LAM:
                continue
            if b + s > 0 and b / (b + s) < 0.58:
                continue
            total = max(1, c.buy_sol)
            if c.buyers and max(c.buyers.values()) / total > 0.35:
                continue
            if c.creator and c.buyers.get(c.creator, 0) / total > 0.28:
                continue
            dip = 0.0
            if c.peak_px > 0 and c.price > 0:
                dip = 1.0 - c.price / c.peak_px
            p_old = c.px_ago(slot, 60)
            vertical = bool(p_old and c.price > 0 and c.price / p_old > 1.8)
            if vertical and dip < 0.10:
                continue                         # never chase the top tick
            # Prefer an absorbed pullback; accept clean momentum at a discount.
            dip_bonus = 26.0 if 0.10 <= dip <= 0.42 else (8.0 if dip < 0.10 else -12.0)
            score = (len(c.buyers) * 1.0 + len(buyers) * 3.0
                     + min(40.0, (b - s) / LAM * 6.0)
                     + (16.0 if lane_b else min(14.0, res_sol * 0.35))
                     + dip_bonus
                     + (6.0 if mint not in self.bought else 0.0))
            if selective and score < 72.0:
                continue
            cands.append((-score, mint, lane_b))
        cands.sort()
        new_buys = 0
        for _neg, mint, lane_b in cands:
            if free <= 0 or new_buys >= 2 or len(orders) >= self.max_orders:
                break
            c = self.coins[mint]
            if self.recycled_fraction(c, slot) > 0.55:
                continue
            size = self.tranche(c, 0.50 if lane_b else 0.34, governor)
            if size < int(MIN_RT * 1.15):
                continue
            c.tries += 1
            self.state[mint] = self.fresh_state(slot)
            orders.append(self.buy(mint, size, slot))
            free -= 1
            new_buys += 1

        if self.batches % 800 == 0:
            for mint in list(self.coins):
                c = self.coins[mint]
                if mint not in self.positions and slot - c.seen > 9000 \
                        and c.reserve < 2 * LAM:
                    del self.coins[mint]
            for user in list(self.wallet_mints):
                dq = self.wallet_mints[user]
                while dq and slot - dq[0][0] > 4000:
                    dq.popleft()
                if not dq:
                    del self.wallet_mints[user]
        return orders[:self.max_orders]

    def on_batch(self, m):
        slot = ai(m.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
        for ev in m.get("events") or []:
            try:
                self.on_event(ev, slot)
            except Exception:
                continue
        for mk in m.get("marks") or []:
            try:
                self.on_mark(mk, slot)
            except Exception:
                continue
        for f in m.get("fills") or []:
            try:
                self.on_fill(f)
            except Exception:
                continue
        try:
            self.on_account(m.get("account"))
        except Exception:
            pass
        try:
            orders = self.decide(slot)
        except Exception:
            orders = []
        return m.get("seq"), orders


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        try:
            if kind == "hello":
                bot.on_hello(msg)
            elif kind == "batch":
                seq, orders = bot.on_batch(msg)
                if isinstance(seq, int):
                    out.write(json.dumps({"type": "reply", "seq": seq,
                                          "orders": orders},
                                         separators=(",", ":")) + "\n")
                    out.flush()
            elif kind == "done":
                break
        except Exception:
            if kind == "batch" and isinstance(msg.get("seq"), int):
                try:
                    out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                          "orders": []},
                                         separators=(",", ":")) + "\n")
                    out.flush()
                except Exception:
                    pass


if __name__ == "__main__":
    main()
