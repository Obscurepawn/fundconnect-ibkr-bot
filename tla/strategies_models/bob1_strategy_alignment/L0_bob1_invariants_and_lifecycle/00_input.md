# 00_input — L0_Bob1StrategyAlignment  (FROZEN at close)

## Target & scope
- System / component: End-to-end **BoB #1** 4-sleeve strategy & monthly HRP Strategic Allocator lifecycle (`us_macro_allweather_v4`, `us_sector_quality_mom_v2`, `hk_etf_southbound_rot_v2`, `hk_southbound_bluechip_v2`, `compute_bob1_monthly_allocation`, `build_weekly_plan`, and CLI `_cmd_plan`).
- Source files & lines in scope:
  - `src/fundconnect_bot/strategies/us_macro.py:350-404` (`UsMacroV4Config`: `china_cap = 0.0`, `staggered_2w = True`, `use_clean_sbc = True`, `use_tlt_upgrade = True`, `use_shy_rate_hike_cash = True`, `ibit_cap = 0.12`)
  - `src/fundconnect_bot/strategies/us_macro.py:646-741` (`_v4_compute_ibit` trend+vol+4-factor PIT Cryptoracle gate; `_v4_compute_china` zeroed when `china_cap <= 0`)
  - `src/fundconnect_bot/strategies/us_macro.py:884-964` (TLT upgrade requiring `sbc_corr <= 0.0`; Antonacci SHY rate-hike USD cash rule)
  - `src/fundconnect_bot/strategies/us_macro.py:1125-1257` (`_apply_staggered_2w_tranches` single-slot alternation `step % 2`, `0.5*T0 + 0.5*T1`, `compute_us_macro_v4_targets` `<= 0.975` cap & drift band)
  - `src/fundconnect_bot/strategies/us_quality_mom.py:344-365` (`UsSqmV2Config`: `trend_gate = "mom_only"`, `top_n = 10`, `hold_rank_limit = 16`, `sector_cap = 2`, `single_name_cap = 0.12`, `drift_band = 0.025`)
  - `src/fundconnect_bot/strategies/us_quality_mom.py:810-985` (`_evaluate_sqm_v2_step`: `mom_only` gate, rank-16 hysteresis buffer, sector cap `<= 2`, single-name cap `<= 0.12`, `2.5%` drift lock & pinning, `<= 0.975` cap)
  - `src/fundconnect_bot/strategies/hk_etf.py:313` (`HK_CORE_CLUSTER = frozenset({"2800.HK", "2828.HK", "3033.HK"})`)
  - `src/fundconnect_bot/strategies/hk_etf.py:490-690` (`_compute_hk_etf_v2_from_features`: `acute_shock`, `own_shock`, `_cluster_blocked` enforcing `|HK_CORE_CLUSTER ∩ selected| <= 1`, GP partial blend with instant `0.0` forced exit on `shocked_syms`, `max_gross = 0.94`)
  - `src/fundconnect_bot/strategies/hk_bluechip.py:362-423` (`solve_boyd_l1_ntz`: exact KKT No-Trade Zone `[u_i, l_i]`, `0 <= w_i <= 0.14`, `sum <= gross_budget`)
  - `src/fundconnect_bot/strategies/hk_bluechip.py:675-750` (`_compute_hk_bluechip_v2_from_features`: `partial_lambda = 0.50`, `min_pos_weight = 0.025`, `min_trade_delta = 0.025` micro-trade filter, single cap `<= 0.14`, `max_gross = 0.92`)
  - `src/fundconnect_bot/strategies/portfolio_alloc.py:307-366` (`apply_excess_slack_recycling` gated by `any(excess > 0.01) and any(slack <= 0.45)`; `apply_rattray_negative_trend_damp` mixed renorm vs all-negative `shy_overflow`)
  - `src/fundconnect_bot/strategies/portfolio_alloc.py:402-472` (`AllocationState`, `save_allocation_state`, `load_allocation_state`)
  - `src/fundconnect_bot/strategies/portfolio_alloc.py:534-560` (`SleeveHistoryStore.slice_up_to` strict PIT `<= asof_date`)
  - `src/fundconnect_bot/strategies/portfolio_alloc.py:695-934` (`compute_bob1_monthly_allocation`: monthly boundary trigger, intra-month retention, `[0.05, 0.60]` bounds, `3%` drift band)
  - `src/fundconnect_bot/strategies/composite.py:519-551` (`_resolve_prev_allocation_state`: resolving prior `AllocationState` from `previous_plan` or `state_dir/bob1_allocation_state.json`)
  - `src/fundconnect_bot/strategies/composite.py:638-860` (`build_weekly_plan` BoB #1 path: sleeve evaluation, `state_dir` persistence, composite aggregation, and `shy_overflow -> SHY.US`)
  - `src/fundconnect_bot/cli.py:367-455` (`_find_previous_plan_before` & `_cmd_plan`)

## Properties to check
- `TypeOK` (safety): Well-typed state domains.
- `ZeroLeverageAndNonNegative` (safety, developer-expectation): Every sleeve weight `>= 0`, every composite target `>= 0`, `sum(alloc) == 1.0`, and `sum(portfolio_targets) <= 1.0`.
- `UsAwV4Stag2WContract` (safety, developer-expectation): Single-slot alternation `step % 2`, `0.5*T0 + 0.5*T1` capped `<= 0.975`, `china_cap == 0`, `sbc_corr > 0 => fresh TLT == 0`, `shy_bear => fresh SHY == 0` (USD cash), `IBIT` gated by trend + 4-factor PIT Cryptoracle.
- `UsSqmV2HysteresisContract` (safety, developer-expectation): `|selected| <= 10`, `sector_count <= 2`, retained stocks satisfy `rank <= 16 & mom > 0`, single-name `<= 0.12`, `2.5%` drift lock retains prior weights.
- `HkEtfV2OrthogonalShockContract` (safety, developer-expectation): `|{2800, 2828, 3033} ∩ selected| <= 1`, shocked assets immediately forced to `0` bypassing GP smoothing, total `<= 0.94`.
- `HkBcV2L1NtzContract` (safety, developer-expectation): Single position `<= 0.14`, L1-NTZ no-trade deadband, `< 2.5%` micro-trade filter, `min_pos_weight >= 0.025`, total `<= 0.92`.
- `HrpStrategicAllocatorContract` (safety, developer-expectation): Monthly trigger strictly PIT `<= asof_date`, `[0.05, 0.60]` bounds (when `shy_overflow == 0`), excess-slack `> 45%` recycling NEVER fires if no active sleeve exists, all-negative Rattray overflow routes strictly to `SHY.US`, `3%` drift band, and same-day re-run idempotency (`~rerun_w_mismatch /\ ~rerun_act_mismatch`) across BOTH `previous_plan` (CLI) and `state_dir`-only entry paths!

## Supplied context and its verification status
- BoB #1 4-sleeve specifications and HRP Strategic Allocator rules — **VERIFIED** directly at the source anchors cited above.
