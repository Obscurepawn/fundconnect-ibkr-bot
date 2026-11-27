# ROADMAP — `ibkr_rebalance`

| Level | Live Module | Mode | Status | Verdict / Finding |
|---|---|---|---|---|
| `L0_gap_sizing_and_hkex` | `L0_GapSizingAndHkex_v2` | transcription | Closed (`_v2` synced 2026-11-27) | `PASS` (5/5 invariants verified across 14,047 primary / 112,383 scale distinct states; 14/14 actions covered) |
| `L1_tws_walk_limit_and_races` | `L1_TwsWalkLimitAndRaces_v2` | fault-injection | Closed (`_v2` synced 2026-11-27) | `retired(fixed, validated by L1_TwsWalkLimitAndRaces_v2)` (6/6 invariants PASS across 1,326 primary / 1,422 scale distinct states; 20/20 actions covered) |
| `L2_two_phase_cash_settlement` | `L2_TwoPhaseCashSettlement_v2` | transcription | Closed (`_v2` synced 2026-11-27) | `retired(fixed, validated by L2_TwoPhaseCashSettlement_v2)` (4/4 invariants PASS across 49 primary / 81 scale distinct states; 12/12 actions covered; `L2-B1` refuted per R6 on one-way path, closed in L4 on bidirectional path) |
| `L3_crash_retry_idempotency` | `L3_CrashRetryIdempotency_v2` | fault-injection | Closed (`_v2` synced 2026-11-27) | `retired(fixed, validated by L3_CrashRetryIdempotency_v2)` (5/5 invariants PASS across 2,452 primary / 3,678 scale distinct states; 18/18 actions covered) |
| `L4_bidirectional_fx_and_settlement` | `L4_BidirectionalFxAndSettlement_v2` | transcription + fault-injection | Closed (`_v2` validated 2026-11-27) | `retired(fixed, validated by L4_BidirectionalFxAndSettlement_v2)` (`R-FX-1` USD rounding+fee guard resolved; 7/7 invariants + native deadlock check PASS across 5,795 primary / 7,284 scale distinct states; 25/25 actions covered) |
