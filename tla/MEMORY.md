# MEMORY — `fundconnect-ibkr-bot`

Running verification index for `/home/obscure/fundconnect-ibkr-bot` (`$WORKSPACE = tla/`).

## execution_models / ibkr_rebalance / L0_gap_sizing_and_hkex — PASS (2026-11-27 sync)
- Mode: transcription
- Spec: `execution_models/ibkr_rebalance/L0_gap_sizing_and_hkex/02_models/L0_GapSizingAndHkex_v2.tla` (v1 frozen at `L0_GapSizingAndHkex.tla`)
- Properties checked: `TypeOK`, `BudgetConservation`, `NoNegativeOrNaNQty`, `HkexTickAndBoardLotValid`, `SellBeforeBuyDeterministicOrder` (14,047 distinct / 16,991 generated in `_v2.cfg`, depth 12, 3s; 112,383 distinct / 130,959 generated in `_v2_scale.cfg`, depth 12, 7s; 14/14 actions covered)
- Finding: none
- Exports: `HkexTickAndBoardLotValid`, `SellBeforeBuyDeterministicOrder`, `BudgetConservation`
- Last synced: 2026-11-27 (`anchors.lock` — pure line-number shift re-anchoring after BoB #1 & bidirectional FX edits)

## execution_models / ibkr_rebalance / L1_tws_walk_limit_and_races — retired (2026-11-27 sync)
- Mode: fault-injection
- Spec: `execution_models/ibkr_rebalance/L1_tws_walk_limit_and_races/02_models/L1_TwsWalkLimitAndRaces_v2.tla` (pre-fix evidence frozen at `L1_TwsWalkLimitAndRaces.tla`)
- Properties checked: `TypeOK`, `LimitNeverExceedsSlippageCeiling`, `NoDuplicateOrderOnModify`, `NoModifyOnTerminalOrder`, `FillAccountingExact`, `CoarseTickWalkReachesNextTick` across live (`8/6/25 bps`) and free 15m delayed (`25/15/60 bps`) protective walk bands (ALL PASS: 1,326 distinct / 2,464 generated in `_v2.cfg`, depth 19, 1s; 1,422 distinct / 2,658 generated in `_v2_scale.cfg`, depth 21, 1s; 20/20 actions covered)
- Finding: retired(fixed, validated by L1_TwsWalkLimitAndRaces_v2)
- Exports: `FillReport` exactness (`{"FILLED", "PARTIAL", "WORKING", "CANCELLED"}`) and crash-free walk-limit termination across live & delayed quotes
- Last synced: 2026-11-27 (`anchors.lock`)

## execution_models / ibkr_rebalance / L2_two_phase_cash_settlement — retired (2026-11-27 sync)
- Mode: transcription
- Spec: `execution_models/ibkr_rebalance/L2_two_phase_cash_settlement/02_models/L2_TwoPhaseCashSettlement_v2.tla` (pre-fix evidence frozen at `L2_TwoPhaseCashSettlement.tla`)
- Properties checked: `TypeOK`, `BuyBudgetWithinCap`, `NoUnintendedVirtualFxPosition`, `ZeroMarginLoanSettledCash` across one-way `USD -> HKD` bootstrap FX domain (ALL PASS: 49 distinct / 55 generated in `_v2.cfg`, depth 9, 1s; 81 distinct / 91 generated in `_v2_scale.cfg`, depth 9, 0s; 12/12 actions covered)
- Finding: retired(fixed, validated by L2_TwoPhaseCashSettlement_v2; L2-B1 refuted per R6 for one-way path, closed in L4 for bidirectional auto-FX)
- Exports: non-borrowed `spendable` cash cap & `FXCONV` physical settlement guarantees
- Last synced: 2026-11-27 (`anchors.lock`)

## execution_models / ibkr_rebalance / L3_crash_retry_idempotency — retired (2026-11-27 sync)
- Mode: fault-injection
- Spec: `execution_models/ibkr_rebalance/L3_crash_retry_idempotency/02_models/L3_CrashRetryIdempotency_v2.tla` (pre-fix evidence frozen at `L3_CrashRetryIdempotency.tla`)
- Properties checked: `TypeOK`, `NoDoubleOrderAcrossClientIds`, `NoStrandedUnfilledTargetOnRetry`, `NoScaledBuyPermanentUnderfill`, `NoDuplicateFxConversionOnRetry` (ALL PASS: 2,452 distinct / 3,012 generated in `_v2.cfg`, depth 17, 1s; 3,678 distinct / 4,518 generated in `_v2_scale.cfg`, depth 17, 1s; 18/18 actions covered)
- Finding: retired(fixed, validated by L3_CrashRetryIdempotency_v2)
- Exports: cross-`clientId` `reqAllOpenOrders()`, `FILLED`-only persistence, `:cap:` intent IDs, pre-Phase-B FX checkpoint
- Last synced: 2026-11-27 (`anchors.lock`)

## execution_models / ibkr_rebalance / L4_bidirectional_fx_and_settlement — retired (2026-11-27)
- Mode: transcription + fault-injection
- Spec: `execution_models/ibkr_rebalance/L4_bidirectional_fx_and_settlement/02_models/L4_BidirectionalFxAndSettlement_v2.tla` (v1 frozen at `L4_BidirectionalFxAndSettlement.tla`)
- Properties checked: `TypeOK`, `NoMarginBorrowingUSD`, `NoMarginBorrowingHKD`, `NoDuplicateFxConversion`, `NoBuyOverspendAfterFx`, `FxDeadbandHonored`, `ZeroDeadlock` + TLC native deadlock check across 9 scenarios (incl. `US_AUTO_FX_FEE_BOUNDARY` `R-FX-1` witness) (ALL PASS: 5,795 distinct / 7,644 generated in `_v2.cfg`, depth 16, 1s; 7,284 distinct / 9,416 generated in `_v2_scale.cfg`, depth 17, 1s; 25/25 actions covered, 0 dead actions)
- Scope verified: Bidirectional `USD <-> HKD` in `execute_market_rebalance(..., auto_fx_rebalance=True)` & `execute_fx_rebalance_only(...)`, `_compute_usd_fx_required` USD rounding+commission buffer (`FxFeeUsd`), `min_fx_rebalance_usd` deadband, `FXCONV -> IDEALPRO` fallback + `get_positions()` Virtual FX exclusion, `ZERO_MARGIN_FX_GUARD` & `ZERO_MARGIN_HKD_FX_GUARD` (same-session `T+2` SEHK sell netting), `L2-B1` USD `T+2` unsettled FX isolation & `require_settled_hkd`, Phase B cash reservation (blocked/rejected/disallowed/working FX), crash-before/after-FX-checkpoint retry idempotency, and IBKR `SettledCash = cleared - worst_outflow` multi-day clearing.
- Finding: retired(fixed, validated by L4_BidirectionalFxAndSettlement_v2) — Review Finding `R-FX-1` (`#149`): `USD -> HKD` `ZERO_MARGIN_FX_GUARD` omitted `round(fx_req_usd)` & IBKR `$2.00` FX commission buffer; fixed via `_compute_usd_fx_required` (`policy.py:310-324, 1423-1546, 1914-1925`).
- Exports: terminal execution-layer closure (`L0..L4`) for BoB #1 bidirectional FX & settlement
- Last synced: 2026-11-27 (`anchors.lock`)

## strategies_models / bob1_strategy_alignment / L0_bob1_invariants_and_lifecycle — retired (2026-12-01 sync)
- Mode: transcription + fault-injection
- Spec: `strategies_models/bob1_strategy_alignment/L0_bob1_invariants_and_lifecycle/02_models/L0_Bob1StrategyAlignment_v2.tla` (pre-fix evidence frozen at `L0_Bob1StrategyAlignment.tla`)
- Properties checked: `TypeOK`, `ZeroLeverageAndNonNegative`, `UsAwV4Stag2WContract`, `UsSqmV2HysteresisContract`, `HkEtfV2OrthogonalShockContract`, `HkBcV2L1NtzContract`, `HrpStrategicAllocatorContract` (ALL PASS across BOTH `HasPrevPlanModes = {TRUE, FALSE}`: 4,242 distinct / 9,122 generated in `_v2.cfg`, depth 8, 4s; 53,402 distinct / 116,522 generated in `_v2_scale.cfg`, depth 11, 24s; 5/5 actions covered, 0 dead actions)
- Finding: retired(fixed, validated by L0_Bob1StrategyAlignment_v2) — Candidate `L0-A`: monthly-boundary same-day re-run without `previous_plan` dropped `state_dir/bob1_allocation_state.json` (`last_eval_asof < target_asof` -> `False` -> `None`), bypassing the `3%` drift band, mutating live sleeve weights, and clobbering `bob1_allocation_state.json`.
- Fix: `portfolio_alloc.py:495-565, 1023-1096` (O(1) shallow `AllocationState.prior_state` snapshot), `composite.py:522-572` (`_resolve_prev_allocation_state` unwraps `loaded.prior_allocation_state()` when `loaded_asof == target_asof`), and `composite.py:680-693` (`SleeveDayRecord` JSON-precision canonicalization for bit-for-bit same-day `plan_sha256` idempotency).
- Exports: end-to-end BoB #1 4-sleeve + monthly HRP Strategic Allocator alignment & same-day re-run idempotency guarantees
- Last synced: 2026-12-01 (`anchors.lock` — pure line-number shift re-anchoring after F2 `active_risk_hrp` & Fix `L1-A`)

## strategies_models / bob1_strategy_alignment / L1_active_risk_hrp_allocator — retired (2026-12-01)
- Mode: transcription + fault-injection
- Spec: `strategies_models/bob1_strategy_alignment/L1_active_risk_hrp_allocator/02_models/L1_ActiveRiskHrpAllocator_v2.tla` (pre-fix evidence frozen at `L1_ActiveRiskHrpAllocator.tla`)
- Properties checked: `TypeOK`, `ZeroLeverageAndStrictBounds`, `ActiveRiskNoRattrayOverflow`, `ActiveRiskMathAndDeCashTrap`, `ModePreservationAndPriorBound`, `SameDayIdempotency`, `PitCausalityAndBackfillSafety` (ALL PASS across all 3 `AllocatorMode`s, `HasPrevPlanModes = {TRUE, FALSE}`, same-day retries/switches, and out-of-order historical backfills: 7,202 distinct / 31,370 generated in `_v2.cfg`, depth 10, 41s; 29,738 distinct / 146,637 generated in `_v2_scale.cfg`, depth 14, 22s; 7/7 actions covered, 0 dead actions)
- Finding: retired(fixed, validated by L1_ActiveRiskHrpAllocator_v2) — Candidate `L1-A`: after an intra-month `RETAINED_INTRA_MONTH` week advanced `bob1_sleeve_history.json` (`last_date = W2`) while `bob1_allocation_state.json` kept `last_eval_asof = W1`, an out-of-order historical `--asof W1` run with another `allocator_mode` bypassed `existing_alloc.last_eval_asof <= target_asof` and overwrote live `bob1_allocation_state.json`.
- Fix: `composite.py:816-861` reads on-disk `existing_hist_last` (`bob1_sleeve_history.json`) and gates both `bob1_sleeve_history.json` and `bob1_allocation_state.json` writes on `is_live_or_newer = existing_hist_last is None or target_asof >= existing_hist_last`; verified by RED->GREEN regression test `test_l1a_regression_historical_backfill_cannot_clobber_intra_month_allocation_state`.
- Exports: F2 `active_risk_hrp` de-cash-trap denominator safety, `shy_overflow == 0`, strict `[0.05, 0.60]` & `us+hk==1.0` budget conservation, cross-mode migration idempotency, and historical backfill disk protection
- Last synced: 2026-12-01 (`anchors.lock`)
