#!/usr/bin/env python3
"""Synthetic pump.fun curve replay harness (test only, not shipped logic).

Generates crowd trade flow on constant-product curves, feeds hello/batch
JSON lines to main.py, applies its orders with 2-slot latency, 1.25% curve
fees + tx fees, 1%-of-reserve order cap, and reports net PnL, distinct
round-tripped mints, max drawdown and protocol checks.
"""
import json
import random
import re
import subprocess
import sys

LAM = 1_000_000_000
K = 30.0 * LAM * 1_073_000_000_000_000  # vq(lamports) * vt(token base units)
CID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class Curve:
    def __init__(self, mint, kind, born, rng):
        self.mint, self.kind, self.born = mint, kind, born
        self.vq = 30.0 * LAM
        self.reserve = 0.0
        self.users = ["u%d_%d" % (born, i) for i in range(rng.randint(18, 60))]
        self.creator = self.users[0]
        self.life = rng.randint(4500, 9500)
        self.strength = rng.uniform(0.7, 1.5)
        self.fate = rng.random()   # hidden: even good-looking coins can dump
        self.done = False

    @property
    def vt(self):
        return K / self.vq

    @property
    def price(self):
        return self.vq / self.vt

    def buy_tokens(self, sol_lam):
        net = sol_lam * 0.9875
        before = self.vt
        self.vq += net
        self.reserve += net
        return before - self.vt

    def sell_tokens(self, tokens):
        before_vq = self.vq
        new_vt = self.vt + tokens
        self.vq = K / new_vt
        gross = before_vq - self.vq
        self.reserve = max(0.0, self.reserve - gross)
        return gross * 0.9875


def phase_bias(c, slot, rng):
    """Return (buy_probability, size_scale) for crowd flow at this age."""
    age = (slot - c.born) / c.life
    if age > 1.0:
        return 0.15, 0.8
    if c.kind == "winner":
        if age < 0.25:
            return 0.78, 1.5
        if age < 0.42:
            return 0.42, 0.9          # absorbed dip
        if age < 0.85:
            return (0.30, 1.3) if c.fate < 0.30 else (0.76, 1.6)
        return 0.45, 1.0
    if c.kind == "mid":
        if age < 0.30:
            return 0.72, 1.0
        if age < 0.48:
            return 0.44, 0.8
        if age < 0.80:
            return (0.32, 1.2) if c.fate < 0.45 else (0.68, 1.1)
        return 0.35, 0.9
    if c.kind == "loser":
        if age < 0.35:
            return 0.66, 0.8
        return 0.28, 1.1              # bleed out
    return 0.52, 0.35                 # dud: thin flow, low reserve


def run(seed, verbose=False):
    rng = random.Random(seed)
    proc = subprocess.Popen([sys.executable, "main.py"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, bufsize=1)
    cash = 10.0 * LAM
    positions = {}       # mint -> [tokens, cost]
    bought, sold = {}, set()
    curves = {}
    pending = []         # (fill_slot, order)
    order_log = []
    errors = []
    peak_eq, max_dd = float(cash), 0.0
    base_ts = 1_765_000_000
    total_slots, step = 54000, 10
    spawn_every = 260
    next_spawn, coin_idx = 0, 0

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    send({"type": "hello", "protocol": "agent-fun/replay/v2", "seed": str(seed),
          "capital": {"lamports": str(10 * LAM)},
          "caps": {"max_open_positions": 5, "max_order_bps_of_real_reserve": 100,
                   "max_orders_per_batch": 16, "shorts": False, "leverage": False},
          "latency_slots": 2,
          "fees": {"protocol_bps_fallback": 95, "creator_bps_fallback": 30,
                   "base_fee_lamports": "5000", "priority_fee_lamports": "100000",
                   "failed_tx_bps": 200}})

    seq = 0
    for slot in range(0, total_slots + 1, step):
        events, fills = [], []
        # spawn coins
        while slot >= next_spawn and slot < total_slots - 6000:
            kind = rng.choices(["winner", "mid", "loser", "dud"],
                               weights=[24, 36, 26, 14])[0]
            mint = "Mint%04d" % coin_idx
            coin_idx += 1
            c = Curve(mint, kind, slot, rng)
            curves[mint] = c
            events.append({"event": "CreateEvent", "mint": mint, "slot": slot,
                           "user": c.creator, "creator": c.creator,
                           "timestamp": base_ts + slot * 0.4,
                           "virtual_sol_reserves": str(int(c.vq)),
                           "virtual_token_reserves": str(int(c.vt)),
                           "real_sol_reserves": "0"})
            next_spawn += spawn_every + rng.randint(-60, 60)
        # crowd flow
        for mint in sorted(curves):
            c = curves[mint]
            if c.done or slot - c.born > c.life + 1500:
                continue
            p_buy, scale = phase_bias(c, slot, rng)
            n_trades = rng.randint(0, 3) if c.kind != "dud" else rng.randint(0, 1)
            for _ in range(n_trades):
                is_buy = rng.random() < p_buy
                user = rng.choice(c.users)
                if is_buy:
                    amt = rng.uniform(0.02, 0.5) * scale * c.strength * LAM
                    tok = c.buy_tokens(amt)
                else:
                    # a sell can only take out SOL the curve actually holds
                    amt = min(rng.uniform(0.03, 0.6) * scale * c.strength * LAM,
                              0.22 * c.reserve)
                    if amt < 0.005 * LAM:
                        continue
                    tok = amt / c.price
                    got = c.sell_tokens(tok)
                    amt = got
                events.append({"event": "TradeEvent", "mint": mint, "slot": slot,
                               "user": user, "creator": c.creator, "is_buy": is_buy,
                               "timestamp": base_ts + slot * 0.4,
                               "sol_amount": str(int(amt)),
                               "token_amount": str(int(tok)),
                               "virtual_sol_reserves": str(int(c.vq)),
                               "virtual_token_reserves": str(int(c.vt)),
                               "real_sol_reserves": str(int(c.reserve))})
            if c.reserve >= 84 * LAM and not c.done:
                c.done = True
                events.append({"event": "CompleteEvent", "mint": mint,
                               "slot": slot, "timestamp": base_ts + slot * 0.4})
        # fills due (latency already encoded as fill_slot)
        still = []
        for fill_slot, o in pending:
            if fill_slot > slot:
                still.append((fill_slot, o))
                continue
            mint, c = o["mint"], curves.get(o["mint"])
            status, reason, q, tok = "filled", "", 0, 0
            if c is None or c.done:
                status, reason = "rejected", "token_complete"
            elif o["side"] == "buy":
                q = int(o["quote_lamports"])
                if q > 0.01 * c.reserve:
                    status, reason = "rejected", "order_too_large"
                elif q + 105000 > cash:
                    status, reason = "rejected", "insufficient_cash"
                elif mint not in positions and len(positions) >= 5:
                    status, reason = "rejected", "max_positions"
                else:
                    tok = int(c.buy_tokens(q))
                    cash -= q + 105000
                    pos = positions.setdefault(mint, [0.0, 0.0])
                    pos[0] += tok
                    pos[1] += q + 105000
                    bought[mint] = bought.get(mint, 0) + q
            else:
                tok = int(o["token_amount"])
                pos = positions.get(mint)
                if not pos or tok > pos[0] * 1.0001:
                    status, reason = "rejected", "insufficient_tokens"
                else:
                    tok = min(tok, int(pos[0]))
                    q = int(c.sell_tokens(tok))
                    cash += q - 105000
                    frac = tok / pos[0] if pos[0] else 1.0
                    pos[0] -= tok
                    pos[1] *= (1 - frac)
                    if pos[0] < 1:
                        del positions[mint]
                    sold.add(mint)
            fills.append({"client_id": o["client_id"], "mint": mint,
                          "side": o["side"], "status": status, "reason": reason,
                          "decided_slot": fill_slot - 2, "slot": slot,
                          "quote_lamports": str(int(q)),
                          "token_amount": str(int(tok)),
                          "fee_lamports": "0", "tx_fee_lamports": "105000"})
        pending = still
        marks = [{"mint": m, "slot": slot,
                  "virtual_quote_reserves": str(int(curves[m].vq)),
                  "virtual_token_reserves": str(int(curves[m].vt)),
                  "real_quote_reserves": str(int(curves[m].reserve))}
                 for m in sorted(curves)
                 if not curves[m].done and slot - curves[m].born <= curves[m].life + 1500]
        seq += 1
        send({"type": "batch", "seq": seq, "slot": slot, "events": events,
              "marks": marks, "fills": fills,
              "account": {"cash_lamports": str(int(cash)),
                          "positions": [{"mint": m, "token_amount": str(int(p[0])),
                                         "cost_lamports": str(int(p[1]))}
                                        for m, p in sorted(positions.items())]}})
        line = proc.stdout.readline()
        if not line:
            errors.append("bot EOF at seq %d" % seq)
            break
        if len(line.encode()) > 65536:
            errors.append("reply too large")
        try:
            reply = json.loads(line)
        except Exception as e:
            errors.append("bad json: %s" % e)
            break
        if reply.get("type") != "reply" or reply.get("seq") != seq:
            errors.append("reply seq mismatch")
        orders = reply.get("orders") or []
        if len(orders) > 16:
            errors.append("too many orders")
        for o in orders:
            if not CID.match(str(o.get("client_id", ""))):
                errors.append("bad client_id %r" % o.get("client_id"))
            amt = o.get("quote_lamports") if o.get("side") == "buy" else o.get("token_amount")
            if not isinstance(amt, str) or not amt.isdigit():
                errors.append("amount not u64 string: %r" % amt)
            order_log.append(json.dumps(o, sort_keys=True))
            pending.append((slot + 2, o))
        eq = cash + sum(p[0] * curves[m].price for m, p in positions.items()
                        if m in curves)
        peak_eq = max(peak_eq, eq)
        if peak_eq > 0:
            max_dd = max(max_dd, 1 - eq / peak_eq)
    # edge batches: empty, complete-only, rejected fill
    for extra in ({"events": [], "marks": [], "fills": []},
                  {"events": [{"event": "CompleteEvent", "mint": "Mint0000",
                               "slot": total_slots, "timestamp": base_ts + 21600}],
                   "marks": [], "fills": [{"client_id": "x-1", "mint": "Mint0000",
                                           "side": "buy", "status": "rejected",
                                           "reason": "order_too_large", "slot": total_slots,
                                           "quote_lamports": "0", "token_amount": "0"}]}):
        seq += 1
        send({"type": "batch", "seq": seq, "slot": total_slots + seq,
              "account": {"cash_lamports": str(int(cash)), "positions": []}, **extra})
        line = proc.stdout.readline()
        if not line or json.loads(line).get("seq") != seq:
            errors.append("edge batch failed")
    send({"type": "done", "seq": seq + 1, "reason": "end",
          "account": {"cash_lamports": str(int(cash)), "positions": []}})
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()
        errors.append("bot did not exit on done")
    # flatten leftovers at mark (harness does this; bot should mostly be flat)
    final = cash + sum(p[0] * curves[m].price * 0.9875
                       for m, p in positions.items() if m in curves)
    rt = sum(1 for m, q in bought.items() if q >= 10_000_000 and m in sold)
    return {"seed": seed, "pnl_sol": (final - 10 * LAM) / LAM,
            "round_trips": rt, "bought_mints": len(bought),
            "max_dd": max_dd, "orders": len(order_log),
            "open_left": len(positions), "errors": errors,
            "log": "\n".join(order_log)}


if __name__ == "__main__":
    seeds = [int(x) for x in sys.argv[1:]] or [1, 2, 3, 4, 5]
    ok = True
    for s in seeds:
        r = run(s)
        print("seed=%d pnl=%+.3f SOL round_trips=%d bought=%d max_dd=%.1f%% "
              "orders=%d open_left=%d errors=%s"
              % (s, r["pnl_sol"], r["round_trips"], r["bought_mints"],
                 r["max_dd"] * 100, r["orders"], r["open_left"], r["errors"] or "none"))
        ok &= r["pnl_sol"] > 0.5 and r["round_trips"] >= 20 and r["max_dd"] < 0.35 \
            and not r["errors"]
    a, b = run(seeds[0]), run(seeds[0])
    det = a["log"] == b["log"]
    print("determinism:", "byte-identical" if det else "MISMATCH")
    ok &= det
    print("SIM", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)
