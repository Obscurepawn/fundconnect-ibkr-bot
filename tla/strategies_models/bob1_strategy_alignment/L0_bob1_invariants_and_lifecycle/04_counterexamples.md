# 04_counterexamples — L0_Bob1StrategyAlignment

## Candidate L0-A — Monthly-Boundary Same-Day Re-run Allocation State Loss & 3% Drift-Band Bypass (`HrpStrategicAllocatorContract`)
- **Classification**: `candidate` (survives `lessons.md` R1–R5 refutation checklist; escalated to `@coordinator [candidate-bug]`).
- **Failing source anchors**:
  - `src/fundconnect_bot/strategies/composite.py:539-551` (`_resolve_prev_allocation_state` rejects `bob1_allocation_state.json` when `date.fromisoformat(loaded.last_eval_asof) < target_asof` is `False`, returning `None`)
  - `src/fundconnect_bot/strategies/composite.py:814-822` (`build_weekly_plan` overwrites `state_dir/bob1_allocation_state.json` with `last_eval_asof = target_asof` on Run 1, and overwrites it AGAIN with corrupted weights on Run 2 because `existing_alloc.last_eval_asof <= target_asof.isoformat()`)
- **Minimal 7-state TLC counterexample (`L0_Bob1StrategyAlignment_bug_weight_drift.cfg`, `--det`, depth 7)**:
  1. **State 1 (`Init`)**: `week = 0`, `has_prev_plan = FALSE`, `disk_alloc.valid = FALSE`.
  2. **State 2 (`EvalWeekPlan`, `week = 1`, Month 1)**: `alloc_action = "INITIALIZED"`, `alloc_w = [350, 250, 200, 200]`, saves `disk_alloc = [w=[350,250,200,200], eval_month=1, eval_asof=1]`.
  3. **State 3 (`CommitAndContinue`)**: advances to `week 1 -> EVAL_WEEK` (`prev_plan_alloc` remains empty since `has_prev_plan = FALSE`).
  4. **State 4 (`EvalWeekPlan`, `week = 2`, Month 1)**: `disk_alloc.eval_asof = 1 < 2` -> `alloc_action = "RETAINED_INTRA_MONTH"`, keeps `[350, 250, 200, 200]`.
  5. **State 5 (`CommitAndContinue`)**: advances to `week 2 -> EVAL_WEEK`.
  6. **State 6 (`EvalWeekPlan`, `week = 3`, Month 2 boundary, `areg = "DRIFT_UNDER_3PCT"`)**:
     - `_resolve_prev_allocation_state` loads `disk_alloc` (`eval_asof = 1 < 3`), returning Month 1 state `[350, 250, 200, 200]`.
     - Monthly boundary (`1 != 2`): proposed Month 2 weights `[330, 270, 200, 200]` have `max_drift = 20 < 30` (`2.0% < 3.0%`).
     - Returns `alloc_action = "RETAINED_DRIFT_BAND"`, `alloc_w = [350, 250, 200, 200]`, and writes `disk_alloc = [w=[350,250,200,200], eval_month=2, eval_asof=3]`.
  7. **State 7 (`RerunSameDay`, `week = 3`, same day!)**:
     - `_resolve_prev_allocation_state` loads `disk_alloc` (`eval_asof = 3`), checks `3 < 3` -> **`FALSE`**, falls through to **`return None`** (`composite.py:551`).
     - `compute_bob1_monthly_allocation(week=3, prev_state=None)` runs cold: bypasses the `3%` drift band (`alloc_action = "INITIALIZED"`), mutates live sleeve weights to `[320, 230, 200, 250]` (**`rerun_w_mismatch = TRUE`, `rerun_act_mismatch = TRUE`**), and permanently clobbers `disk_alloc` (`bob1_allocation_state.json`) with `[320, 230, 200, 250]`!
- **R1–R5 Refutation Verification**:
  - **R1 (Denotation)**: `disk_alloc` matches `bob1_allocation_state.json` verbatim (`composite.py:539-551, 814-822`).
  - **R2 (Reachability)**: Directly reachable via public API `build_weekly_plan(asof_date=D, strategy_profile="bob1", state_dir=state_dir)` (`previous_plan=None` default) AND via CLI `fundconnect-bot plan --state-dir state/ --out-dir <fresh_or_pruned_dir>` when no strictly older `plan_*.json` exists in `--out-dir`. (`tests/test_bob1_strategies.py:582-632` missed this because it only tested intra-month `2026-11-06 -> 2026-11-13` with an intact `out_dir`!)
  - **R3 (Fix direction)**: Persist the pre-evaluation prior `AllocationState` snapshot (e.g. `prev_state` / `prev_weights`, `prev_shy_overflow_weight`, `prev_eval_month`, `prev_eval_asof`, `prev_rebalance_asof`) inside `bob1_allocation_state.json` whenever a monthly boundary evaluation updates `last_eval_asof`, and have `_resolve_prev_allocation_state` return that exact pre-`target_asof` snapshot when `loaded.last_eval_asof == target_asof.isoformat()`! That guarantees 100% bit-for-bit identical `sleeve_weights`, `shy_overflow`, `action`, `max_drift`, and `plan_sha256` on same-day re-runs even without `previous_plan`.
  - **R4 (Guards)**: No other guard intercepts `prev_alloc_state = None` in `composite.py:674-703` or `portfolio_alloc.py:695-933`.
  - **R5 (Severity)**: High — silently bypasses the `3%` drift band, changes live portfolio weights on same-day retry, and permanently corrupts persisted `bob1_allocation_state.json`.
