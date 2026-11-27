# 05_output — L0_Bob1StrategyAlignment  (FROZEN at close of v1)

## What this level proved (v1)
- **`ZeroLeverageAndNonNegative`, `UsAwV4Stag2WContract`, `UsSqmV2HysteresisContract`, `HkEtfV2OrthogonalShockContract`, `HkBcV2L1NtzContract`**: **PASS** across all reachable multi-week / multi-month transitions, regime switches, and same-day re-runs (`4,081` generated / `1,641` distinct states, depth `8`, `2s` on `L0_Bob1StrategyAlignment_cli_only.cfg`, `5 / 5` action coverage).
- **`HrpStrategicAllocatorContract`**:
  - **PASS** when a strictly older `previous_plan` is supplied (`HasPrevPlanModes = {TRUE}`, CLI path with intact `plans/` directory).
  - **VIOLATED (`candidate L0-A`)** when `state_dir` is used without `previous_plan` (`HasPrevPlanModes = {FALSE}`): 7-state minimal counterexample (`L0_Bob1StrategyAlignment_bug_weight_drift.cfg`, `103` gen / `87` dist, depth `7`, `1s`).

## Finding
- **Candidate L0-A (`HrpStrategicAllocatorContract` — monthly-boundary same-day re-run drops `bob1_allocation_state.json` & bypasses 3% drift band)**:
  `candidate(_resolve_prev_allocation_state rejects state_dir/bob1_allocation_state.json when loaded.last_eval_asof == target_asof and returns None, causing same-day re-runs on a monthly boundary without previous_plan to bypass the 3% drift band, mutate live portfolio sleeve weights, and permanently overwrite bob1_allocation_state.json)` — `src/fundconnect_bot/strategies/composite.py:539-551, 814-822`.

## Next step
- Escalate Candidate L0-A to `@coordinator [candidate-bug]` for code fix by the owning engineer (`bob1-integrator` / `bob1-hk-alloc`), then verify the fix in `L0_Bob1StrategyAlignment_v2.tla` across primary + scale cfgs with 100% action coverage!
