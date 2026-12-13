# Crowd-Confirmed Dip Pyramid — Pump.fun Paper Replay Bot

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/iqbalrebel27/pump-dip-pyramid-replay/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/iqbalrebel27/pump-dip-pyramid-replay/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

Bounty: https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750

A deterministic paper-trading bot for the `agent-fun/replay/v2` harness
(10 SOL, 6-hour unseen Pump.fun replay, ranked by net PnL). Stdlib-only
Python; reads `hello`/`batch`/`done` JSON lines on stdin and answers every
batch with one `reply` line.

## Strategy

Most fresh curves die, so the bot never buys a launch tick:

- **Crowd confirmation first** — entry requires broad distinct-buyer
  breadth, positive recent net buy flow, no dominant wallet, no creator
  dominance, and a low share of wallets recycled across many fresh mints.
- **Buy the absorbed dip** — candidates score highest on a 10–42% pullback
  from peak price while the crowd is still net-buying and the real reserve
  is intact; clean momentum is accepted at a discount, vertical top ticks
  are never chased.
- **Dip pyramid** — up to three extra tranches, only into further absorbed
  dips (or confirmed strength) with crowd flow still positive.
- **Earned / progressive sizing** — tranche size ramps up only as round
  trips are banked and realised PnL grows, and shrinks after losses;
  every order respects the 1%-of-real-reserve cap.
- **Layered harvest** — partial exits at +45% and +95%, full exit at
  +155%, plus a trailing stop so winners are ridden, not dumped early.
- **Reserve-shock trapdoor** — instant exit on a ≥15% reserve drop from
  peak, a whale sell, curve completion, the graduation door (≥76 SOL
  reserve), a −17% hard stop, crowd flow flipping to net selling, or a
  stale/dead coin.
- **Drawdown brake** — size halves past 16% drawdown and new buys halt
  past 28%, far inside the 50% guardrail. The bot also flattens itself
  near the end of the 6-hour window instead of relying on the harness.

## Verification

`sim_test.py` is a synthetic constant-product curve replay harness (crowd
flow, hidden per-coin fates including mid-run dumps, 2-slot latency,
1.25% curve fees + tx fees, 1% order cap). Across 8 seeds the bot finished
strongly positive with 159–172 distinct mints round-tripped, max drawdown
≤3.5%, byte-identical order logs across repeated runs, and no protocol
errors (reply size/order caps, client-id format, u64-string amounts, empty
batches, complete events, rejected fills).

Run it with: `python3 sim_test.py 1 2 3`

## License

MIT — see `LICENSE`.
