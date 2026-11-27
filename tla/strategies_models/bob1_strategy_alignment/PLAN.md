# PLAN — bob1_strategy_alignment

## Goal
Formally verify end-to-end alignment between production **BoB #1** strategy code (`us_macro.py` v4, `us_quality_mom.py` v2, `hk_etf.py` v2, `hk_bluechip.py` v2, `portfolio_alloc.py`, `composite.py`, `cli.py`) and the normative BoB #1 multi-sleeve specification across multi-week / multi-month lifecycles, regime transitions, state carry-forward, and same-day re-runs.

## Abstraction Ladder
- **L0 — `L0_bob1_invariants_and_lifecycle`**: Full 4-sleeve + monthly HRP Strategic Allocator + composite portfolio lifecycle model (staggered 2W K=2 tranches, US SQM rank hysteresis & sector cap & 2.5% drift lock, HK ETF orthogonal cluster dedup & instant shock exit bypassing GP smoothing, HK BlueChip Boyd L1-NTZ & 2.5% micro-trade filter & 14% cap, monthly causal HRP + excess-slack recycling + Rattray all-negative SHY overflow + 3% drift band + same-day re-run idempotency).
