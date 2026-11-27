# ROADMAP — `fundconnect-ibkr-bot`

## Active Ladder 1: `execution_models / ibkr_rebalance`

| Level | Live Module | Concern | Status | Verdict / Finding |
|---|---|---|---|---|
| `L0_gap_sizing_and_hkex` | `L0_GapSizingAndHkex_v2` | 6-tier gap classification, defensive redirect budget conservation, HKEX Spread Table tick rounding, board-lot sizing, deterministic Phase A -> Phase B order sorting | Closed (`_v2` synced 2026-11-27) | `PASS` (14,047 primary / 112,383 scale distinct states; 0 violations; 14/14 actions) |
| `L1_tws_walk_limit_and_races` | `L1_TwsWalkLimitAndRaces_v2` | `IbAsyncBrokerAdapter` + `_execute_orders_with_walk` vs async TWS `OrderStatus` transitions, `get_quotes()` socket callback races, `DoneStates` guard, `Error 104` rollback, coarse-tick walk continuation, live & delayed protective limits | Closed (`_v2` synced 2026-11-27) | `retired(fixed, validated by L1_TwsWalkLimitAndRaces_v2)` (`L1-A..C`, `M1` resolved; 1,326 primary / 1,422 scale distinct states; 20/20 actions) |
| `L2_two_phase_cash_settlement` | `L2_TwoPhaseCashSettlement_v2` | Two-phase sell-before-buy cash accounting, `USD` (`T+1`) & `HKD` (`T+2`) `CashBalance` vs `SettledCash` vs `AvailableFunds`, `FXCONV` physical conversion, `ZERO_MARGIN_FX_GUARD` (one-way bootstrap path) | Closed (`_v2` synced 2026-11-27) | `retired(fixed, validated by L2_TwoPhaseCashSettlement_v2)` (`L2-A`, `L2-B2` resolved; `L2-B1` refuted per R6 on one-way path; 49 primary / 81 scale distinct states; 12/12 actions) |
| `L3_crash_retry_idempotency` | `L3_CrashRetryIdempotency_v2` | Crash/retry idempotency across `ExecutionState.completed_intents`, `reqAllOpenOrders()` across `clientId`s, `FILLED`-only persistence, `:cap:` buy intent IDs, and pre-Phase-B FX checkpoint | Closed (`_v2` synced 2026-11-27) | `retired(fixed, validated by L3_CrashRetryIdempotency_v2)` (`L3-A..D` resolved; 2,452 primary / 3,678 scale distinct states; 18/18 actions) |
| `L4_bidirectional_fx_and_settlement` | `L4_BidirectionalFxAndSettlement_v2` | Bidirectional `USD <-> HKD` auto-FX (`execute_market_rebalance` + `execute_fx_rebalance_only`), `_compute_usd_fx_required` (`R-FX-1`), `min_fx_rebalance_usd` deadband, `FXCONV -> IDEALPRO` fallback, `ZERO_MARGIN_FX_GUARD` / `ZERO_MARGIN_HKD_FX_GUARD`, `T+2` unsettled FX isolation (`L2-B1` + `require_settled_hkd`), Phase B cash reservation, crash-before/after-FX-checkpoint retry idempotency | Closed (`_v2` validated 2026-11-27) | `retired(fixed, validated by L4_BidirectionalFxAndSettlement_v2)` (`R-FX-1` resolved; 7/7 invariants + deadlock check; 5,795 primary / 7,284 scale distinct states; 0 violations; 25/25 actions) |

## Active Ladder 2: `strategies_models / bob1_strategy_alignment`

| Level | Live Module | Concern | Status | Verdict / Finding |
|---|---|---|---|---|
| `L0_bob1_invariants_and_lifecycle` | `L0_Bob1StrategyAlignment_v2` | BoB #1 4-sleeve alignment (`us_macro` v4 Staggered 2W, `us_sqm` v2 hysteresis/sector cap/drift lock, `hk_etf` v2 cluster dedup/instant shock exit, `hk_bluechip` v2 Boyd L1-NTZ/micro-trade filter/14% cap), monthly causal HRP Strategic Allocator (`[0.05, 0.60]`, slack recycling, all-negative Rattray -> `SHY.US`, 3% drift band), and same-day re-run idempotency (`previous_plan` & `state_dir`-only) | Closed (`_v2` validated 2026-11-27) | `retired(fixed, validated by L0_Bob1StrategyAlignment_v2)` (`L0-A` monthly-boundary same-day re-run drift-band bypass fixed via shallow `prior_state` + JSON canonicalization; 7/7 invariants PASS across 4,242 primary / 53,402 scale distinct states; 5/5 actions) |

## Backlog (secondary components)
- `strategies_models / composite_hysteresis` — Holiday deferral edge cases (`src/fundconnect_bot/data/calendars.py`) and live IBKR weight attribution edge cases (`LiveSleeveState.from_live_portfolio_weights`).
