# 00_input — L1_ActiveRiskHrpAllocator (FROZEN at close)

## Inputs from the previous level (`L0_bob1_invariants_and_lifecycle`)
- `ZeroLeverageAndNonNegative`: all 4 BoB #1 sleeves stay non-negative with zero leverage and bounded sleeve caps (`us_macro <= 975`, `us_sqm <= 975`, `hk_etf <= 940`, `hk_bluechip <= 920`).
- `HrpStrategicAllocatorContract`: monthly causal PIT slicing (`<= asof_date`), O(1) shallow `AllocationState.prior_state` snapshot, and same-day re-run idempotency under single-mode `hrp_strategic` (`Fix L0-A1/A2/A3`).

## New code references modeled at this level
- `src/fundconnect_bot/strategies/portfolio_alloc.py:58-84` — `AllocatorMode = Literal["active_risk_hrp", "hrp_strategic", "minvar_lw"]`, `VALID_ALLOCATOR_MODES`, `DEFAULT_ACTIVE_VOL_FLOOR = 0.35`, and strict `parse_allocator_mode(...)`.
- `src/fundconnect_bot/strategies/portfolio_alloc.py:185-224` — `build_active_risk_lw_cov(...)`: validates `0 < active_vol_floor <= 1`, computes 5d-overlap annualized Ledoit-Wolf covariance with `vol_floor=0.05`, scales each sleeve's volatility by `1 / max(1 - mean_slack_126d, active_vol_floor)`, and preserves the exact correlation matrix.
- `src/fundconnect_bot/strategies/portfolio_alloc.py:377-397` — `active_risk_hrp(...)`: end-to-end F2 (`CS1_ActiveRisk_HRP`, 3 DOF) target weights via `solve_hrp(cov_active, min_w=0.05, max_w=0.60)`.
- `src/fundconnect_bot/strategies/portfolio_alloc.py:496-565` — `AllocationState` persistence and `AllocationState.from_dict(...)` preserving `"active_risk_hrp"` verbatim without coercion to `"hrp_strategic"`.
- `src/fundconnect_bot/strategies/portfolio_alloc.py:808-1120` — `compute_bob1_monthly_allocation(...)`: multi-mode dispatch (`active_risk_hrp` omits `apply_excess_slack_recycling` and `apply_rattray_negative_trend_damp`, keeping `shy_overflow == 0` even under all-negative 126d returns), warmup prior (`< 25` obs), and `3%` monthly drift band.
- `src/fundconnect_bot/strategies/composite.py:522-572, 660-899` — `_resolve_prev_allocation_state(...)` mode-matching + `prior_allocation_state()` unwrap, `build_weekly_plan(...)`, and `Fix L1-A` disk persistence guard (`composite.py:816-861`) gating BOTH `bob1_sleeve_history.json` and `bob1_allocation_state.json` on `is_live_or_newer` (`existing_hist_last is None or target_asof >= existing_hist_last`).
- `src/fundconnect_bot/cli.py:368-454, 715-727` — CLI `plan --allocator-mode` choices (`active_risk_hrp` default, `hrp_strategic`, `minvar_lw`), `_find_previous_plan_before`, and `_cmd_plan` mode parsing.

## Supplied context and its verification status
- F2 (`CS1_ActiveRisk_HRP`, 3 DOF) promoted by Blind Lockbox (`TradeMaster/studies/fundconnect-202611/loop_eng_alloc/track_core_sat/allocators_loop1.py:50-141`) uses `lookback=126`, `overlap_k=5`, `vol_floor=0.05`, `active_vol_floor=0.35`, `[0.05, 0.60]` HRP box bounds, zero Rattray/slack overlays (`shy_overflow=0`), and `3%` monthly drift band — **VERIFIED** via exact `< 1e-12` numerical parity test `tests/test_bob1_strategies.py::test_active_risk_hrp_exact_parity_against_loop_eng_alloc_reference`.
- Weekly Friday `09:15 HKT` plan cron invokes `plan --strategy-profile bob1 --allocator-mode active_risk_hrp --rebalance-day friday --state-dir state` sequentially (single-writer per cron trigger, with possible operator retries, mode switches, or historical `--asof` inspection runs) — **VERIFIED** at `deploy/fundconnect-plan.service:11` and `src/fundconnect_bot/cli.py:382-454`.
