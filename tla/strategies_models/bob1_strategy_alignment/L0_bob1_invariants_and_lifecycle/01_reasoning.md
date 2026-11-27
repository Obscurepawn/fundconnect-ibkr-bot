# 01_reasoning — L0_Bob1StrategyAlignment

## Modeling strategy & exact scaled arithmetic
1. **Per-mille integer weight representation (`1000 == 1.000`)**:
   - Every normative BoB #1 threshold maps to an exact integer: `INVESTED_BUDGET = 975`, `hk_etf max_gross = 940`, `hk_bc max_gross = 920`, `max_w = 600`, `excess_slack_thresh = 450`, `rattray_max_damp = 350`, `hk_bc max_single = 140`, `us_sqm / ibit cap = 120`, `min_w = 50`, `alloc drift_band = 30`, `us_sqm drift_band = hk_bc min_pos_weight = min_trade_delta = 25`.

2. **Multi-week / multi-month lifecycle with same-day re-run**:
   - `week \in 0..MaxWeeks` steps through Month 1 (`week 1, 2`) and Month 2 (`week 3`, plus `week 4` in scale), exercising initialization, intra-month retention, monthly boundary re-evaluation, and `RerunSameDay` on EVERY week.
   - `HasPrevPlanModes = {TRUE, FALSE}` models BOTH real invocation topologies of `build_weekly_plan(..., strategy_profile="bob1", state_dir=state_dir)`:
     - `has_prev_plan = TRUE`: CLI `_cmd_plan` (`cli.py:392`) with an intact `plans/` directory containing strictly older `plan_<YYYYMMDD>.json`.
     - `has_prev_plan = FALSE`: direct Python call `build_weekly_plan(..., state_dir=state_dir)` (`previous_plan` defaults to `None` at `composite.py:565`) OR CLI `_cmd_plan` with a rotated/empty/staging `--out-dir` while `--state-dir` persists across months.

3. **Denotation precision checks (`lessons.md` R1)**:
   - **US Macro v4 staggered 2W**: Instantaneous regime gates (`sbc_corr > 0 => TLT == 0`, `shy_bear => SHY == 0`, `IBIT` trend + 4-factor Cryptoracle) govern the fresh weekly tranche (`fresh_raw`), while `0.5 * T0 + 0.5 * T1` smoothly blends the two alternating 2W slots (`step % 2`). `china_cap == 0` holds for both `fresh_raw` and `blended`.
   - **Rattray all-negative bounds**: `[0.05, 0.60]` applies to base HRP, slack-recycled, and mixed-sign Rattray weights (`shy_overflow == 0`). When ALL 4 sleeves have negative 126d returns (`portfolio_alloc.py:364-365`), `damped = w * pen` scales every sleeve down by `pen \in [0.65, 1.0)` (down to `0.05 * 0.65 = 0.0325`) so released capital `1.0 - sum(damped)` routes strictly to `SHY.US` without re-leveraging.

4. **Candidate bug found by TLC (`L0-A`)**:
   - `_resolve_prev_allocation_state` (`src/fundconnect_bot/strategies/composite.py:539-551`) checks `date.fromisoformat(loaded.last_eval_asof) < target_asof`, while `build_weekly_plan` (`src/fundconnect_bot/strategies/composite.py:814-822`) overwrites `state_dir/bob1_allocation_state.json` with `last_eval_asof = target_asof` on Run 1.
   - On a monthly boundary where Run 1 evaluates against Month M-1 (`RETAINED_DRIFT_BAND` or `REBALANCED`) and `previous_plan is None`, a same-day re-run (`Run 2` at `target_asof`) rejects `bob1_allocation_state.json` (`target_asof < target_asof` is `False`) and returns `None`!
   - `compute_bob1_monthly_allocation` then runs cold (`action = "INITIALIZED"`), bypassing the `3%` drift band, silently mutating live sleeve weights from retained Month M-1 weights to proposed Month M weights, and permanently clobbering `bob1_allocation_state.json` on disk.
