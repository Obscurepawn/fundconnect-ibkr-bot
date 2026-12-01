# 05_output — L1_ActiveRiskHrpAllocator (FROZEN at close)

## What this level proved
Under `L1_ActiveRiskHrpAllocator_v2.tla` across all 3 `AllocatorMode`s (`active_risk_hrp`, `hrp_strategic`, `minvar_lw`), both `HasPrevPlanModes = {TRUE, FALSE}`, `MaxWeeks = 3..4`, repeated same-day re-runs (`1..2`), same-day mode switches, out-of-order historical backfills against live `state_dir`, 100% defensive cash slack boundary, and all-negative 126d bear market regimes, TLC exhaustively proved **7/7 invariants + 0 deadlocks**:
1. `TypeOK`
2. `ZeroLeverageAndStrictBounds`: exact `us_budget + hk_budget == 1000`, zero leverage, and strict `[50, 600]` (`[5%, 60%]`) bounds for `active_risk_hrp` and `minvar_lw`.
3. `ActiveRiskNoRattrayOverflow`: `active_risk_hrp` and `minvar_lw` strictly emit `shy_overflow == 0` even under `ALL_NEG_RATTRAY` (where `hrp_strategic` routes `shy_overflow > 0`).
4. `ActiveRiskMathAndDeCashTrap`: `invested_frac >= ActiveVolFloor > 0` (zero division-by-zero even at `mean_slack == 100%`), `active_vol >= raw_vol` (strictly `>` when `mean_slack > 0`), correlation-matrix preservation, and strict de-cash-trap monotonicity (`w_act_hrp.hk_etf < w_raw_hrp.hk_etf` under `CASH_TRAP_HK`).
5. `ModePreservationAndPriorBound`: zero cross-mode state leakage, `disk_alloc.mode == active_mode`, and strict O(1) prior-state causality (`prior.eval_asof < eval_asof /\ prior.mode == mode`).
6. `SameDayIdempotency`: repeated same-day re-runs (including after `hrp_strategic -> active_risk_hrp` migration or same-day mode switch) preserve bit-identical weights, `shy_overflow`, `action`, and `allocator_mode`.
7. `PitCausalityAndBackfillSafety`: strict PIT causality (`max_hist_used <= week`) and zero disk-state clobbering by out-of-order historical `--asof` backfills (`Fix L1-A`).

- **Primary (`L1_ActiveRiskHrpAllocator_v2.cfg`, `--det --coverage`)**: `7,202` distinct / `31,370` generated states, depth `10`, `41s` — **PASS**.
- **Scale (`L1_ActiveRiskHrpAllocator_v2_scale.cfg`, `workers=4 --coverage`)**: `29,738` distinct / `146,637` generated states, depth `14`, `22s` — **PASS**.

## Finding
- **Candidate `L1-A`**: **retired (`fixed`, validated by `L1_ActiveRiskHrpAllocator_v2`)**. Caught live `bob1_allocation_state.json` clobbering during intra-month retention when an older `--asof` run with a different `allocator_mode` targeted the live `state_dir`. Fixed in `src/fundconnect_bot/strategies/composite.py:816-861` and covered by regression test `tests/test_bob1_strategies.py::test_l1a_regression_historical_backfill_cannot_clobber_intra_month_allocation_state`.

## Fidelity & coverage
- **Fidelity**: 6 transitions modeled (`EvalWeekPlan`, `RerunSameDay`, `SwitchModeSameDay`, `HistoricalBackfill`, `CommitAndContinue`, `Terminate`), all cited to exact `file:line`; `0` `UNCLEAR/TODO`; abstractions documented in `01_reasoning.md`.
- **Code coverage**: modeled 7 of 7 relevant F2 allocator & persistence functions/branches (`parse_allocator_mode`, `build_active_risk_lw_cov`, `active_risk_hrp`, `AllocationState.from_dict`, `compute_bob1_monthly_allocation`, `_resolve_prev_allocation_state`, `build_weekly_plan` state persistence guard).
- **Model coverage**: TLC `--coverage` — **7/7 actions fired, 0 dead actions** across both primary and scale cfgs; all non-vacuous invariant branches verified (`CASH_TRAP_HK` de-cash-trap hit `3,108` times, `ActiveRiskNoRattrayOverflow` hit `19,824` times, `prior.valid` hit `10,800` times).

## Exports to the next level
- `ActiveRiskNoRattrayOverflow` (`shy_overflow == 0` under `active_risk_hrp`, ensuring `us_target_budget + hk_target_budget == 1.00000000` cleanly feeds `L4_BidirectionalFxAndSettlement_v2`).
- `ModePreservationAndPriorBound` & `PitCausalityAndBackfillSafety` (`Fix L1-A` guarantees live `state_dir` integrity across mode switches, same-day retries, and historical dry-runs).
