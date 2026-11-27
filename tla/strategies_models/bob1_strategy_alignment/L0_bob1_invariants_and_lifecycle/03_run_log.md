# 03_run_log — L0_Bob1StrategyAlignment

## Run 1 — Primary Configuration (`HasPrevPlanModes = {TRUE, FALSE}`) (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L0_Bob1StrategyAlignment.tla L0_Bob1StrategyAlignment.cfg --det`
- Result: **VIOLATED** (`HrpStrategicAllocatorContract` — exit 12).
- Metrics: `2` initial states, `2,427` states generated, `1,123` distinct states found, depth **`7`**, elapsed **`2s`**.
- Violation: `rerun_act_mismatch = TRUE` on State 7 (`RerunSameDay` at `week = 3`, Month 2 boundary, `has_prev_plan = FALSE`: Run 1 `RETAINED_DRIFT_BAND` -> Run 2 `INITIALIZED`).

## Run 2 — Targeted Weight-Mutation Counterexample (`DRIFT_UNDER_3PCT`, `HasPrevPlanModes = {FALSE}`) (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L0_Bob1StrategyAlignment.tla L0_Bob1StrategyAlignment_bug_weight_drift.cfg --det`
- Result: **VIOLATED** (`HrpStrategicAllocatorContract` — exit 12).
- Metrics: `1` initial state, `103` states generated, `87` distinct states found, depth **`7`**, elapsed **`1s`**.
- Violation: BOTH `rerun_w_mismatch = TRUE` AND `rerun_act_mismatch = TRUE` on State 7 (`RerunSameDay` at `week = 3`):
  - State 6 (Run 1): `alloc_action = "RETAINED_DRIFT_BAND"`, `alloc_w = [us_macro |-> 350, us_sqm |-> 250, hk_etf |-> 200, hk_bluechip |-> 200]`, overwrote `disk_alloc.eval_asof = 3`.
  - State 7 (Run 2, same day `week = 3`): `_resolve_prev_allocation_state` rejected `disk_alloc` (`3 < 3` is `FALSE`) -> returned `NULL` -> `alloc_action = "INITIALIZED"`, `alloc_w = [us_macro |-> 320, us_sqm |-> 230, hk_etf |-> 200, hk_bluechip |-> 250]`, permanently clobbering `disk_alloc`!

## Run 3 — CLI-Only Control Run (`HasPrevPlanModes = {TRUE}`) & Coverage (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L0_Bob1StrategyAlignment.tla L0_Bob1StrategyAlignment_cli_only.cfg --det`
- Result: **PASS** (exit 0; all 7 invariants hold when strictly older `previous_plan` is present).
- Metrics: `1` initial state, **`4,081` states generated**, **`1,641` distinct states**, depth **`8`**, elapsed **`2s`** (optimistic FP collision prob `2.2E-13`).
- Coverage (`coverage.sh L0_Bob1StrategyAlignment.tla L0_Bob1StrategyAlignment_cli_only.cfg --det`): **all `5 / 5` actions fired (`0` dead actions)**: `Init` (1), `EvalWeekPlan` (530), `RerunSameDay` (530), `CommitAndContinue` (580), `Terminate` (0 distinct, 480 generated).

## Run 4 — Post-Fix `L0_Bob1StrategyAlignment_v2` Primary (`HasPrevPlanModes = {TRUE, FALSE}`) (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L0_Bob1StrategyAlignment_v2.tla L0_Bob1StrategyAlignment_v2.cfg --det`
- Constants: `MaxWeeks = 3`, `MaxSameDayReruns = 1`, `HasPrevPlanModes = {TRUE, FALSE}`, all 6 `AllocRegimes`, 4 `SleeveBundles`.
- Result: **PASS** (exit 0; all 7 invariants hold across BOTH `previous_plan` and `state_dir`-only paths; Candidate `L0-A` retired as `retired(fixed)`).
- Metrics: `2` initial states, **`9,122` states generated**, **`4,242` distinct states**, depth **`8`**, elapsed **`4s`** (optimistic FP collision prob `1.1E-12`).
- Coverage (`coverage.sh L0_Bob1StrategyAlignment_v2.tla L0_Bob1StrategyAlignment_v2.cfg --det`): **all `5 / 5` actions fired (`0` dead actions)**: `Init` (2), `EvalWeekPlan` (1,060), `RerunSameDay` (1,060), `CommitAndContinue` (2,120), `Terminate` (0 distinct, 1,920 generated).

## Run 5 — Post-Fix `L0_Bob1StrategyAlignment_v2` High-Effort Scale (`MaxWeeks = 4`, `MaxSameDayReruns = 2`) (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L0_Bob1StrategyAlignment_v2.tla L0_Bob1StrategyAlignment_v2_scale.cfg --det`
- Constants: `MaxWeeks = 4`, `MaxSameDayReruns = 2` (Run 1 -> Run 2 -> Run 3 same-day retries across M1W1, M1W2, M2W1, M2W2), `HasPrevPlanModes = {TRUE, FALSE}`, all 6 `AllocRegimes`, 6 `SleeveBundles`.
- Result: **PASS** (exit 0; zero invariant violations; zero deadlocks).
- Metrics: `2` initial states, **`116,522` states generated**, **`53,402` distinct states**, depth **`11`**, elapsed **`24s`** (actual FP collision prob `5.0E-11`).
- Coverage (`coverage.sh L0_Bob1StrategyAlignment_v2.tla L0_Bob1StrategyAlignment_v2_scale.cfg --det`): **all `5 / 5` actions fired (`0` dead actions)**: `Init` (2), `EvalWeekPlan` (8,900), `RerunSameDay` (17,800), `CommitAndContinue` (26,700), `Terminate` (0 distinct, 19,800 generated).
