# 01_reasoning — L1_ActiveRiskHrpAllocator

## The one concern this level adds
Multi-mode monthly causal portfolio allocation introducing Blind-Lockbox-promoted **F2 (`active_risk_hrp`)** alongside legacy `hrp_strategic` and `minvar_lw`, covering:
1. Invested-only active-risk volatility scaling (`sigma_i / max(1 - mean_slack_126d, active_vol_floor)`), denominator safety at `100%` defensive cash (`mean_slack == 1.0`), correlation-matrix preservation, and strict de-cash-trap weight reduction relative to raw-vol HRP.
2. Strict `shy_overflow == 0` and `[0.05, 0.60]` box bounds under `active_risk_hrp` even when all 4 sleeves have negative trailing 126d returns.
3. Cross-mode lifecycle safety (`hrp_strategic -> active_risk_hrp` migration, same-day mode switch, repeated same-day re-runs across `previous_plan \in {TRUE, FALSE}`, and out-of-order historical backfill invocations against a live `state_dir`).

## Mode
**Faithful transcription + fault injection** — directly transcribes `build_active_risk_lw_cov`, `compute_bob1_monthly_allocation`, `_resolve_prev_allocation_state`, and `build_weekly_plan`'s disk persistence guard (`composite.py:816-861`) while injecting operator faults (missing `previous_plan`, repeated same-day re-runs, same-day mode switches, out-of-order historical backfills `asof < live_week`, 100% cash slack boundary, and all-negative 126d bear market stress).

## Concrete vs abstracted
| Modeled concretely | Abstracted / factorized (and why sound) |
|---|---|
| `invested_frac = Max2(1000 - slack, ActiveVolFloor)` and `active_vol = (raw_vol * 1000) \div invested_frac` in per-mille integers | Continuous IEEE-754 Ledoit-Wolf shrinkage & off-diagonal single-linkage clustering (exact `< 1e-12` parity against `allocators_loop1.py` is proved by Python unit tests in `tests/test_bob1_strategies.py`; diagonal inverse-variance HRP bisection + box projection `[50, 600]` is modeled concretely in TLA+ to verify denominator safety, bounds, and de-cash-trap monotonicity). |
| `_resolve_prev_allocation_state` mode-match (`cand.allocator_mode == req_mode`, `loaded.allocator_mode == req_mode`) and shallow `prior_state` unwrap on `loaded_asof == target_asof` | Underlying 4 intra-sleeve engines (`us_macro` v4, `us_sqm` v2, `hk_etf` v2, `hk_bluechip` v2) — already closed and exported by `L0_Bob1StrategyAlignment_v2`. |
| `composite.py:816-861` disk persistence guard comparing both `existing_hist_last` (`bob1_sleeve_history.json`) and `existing_alloc.last_eval_asof` | Atomic POSIX temp-file rename (`tmp.replace(path)`) assumed atomic on local ext4/WSL2 filesystem. |
| Exact `MaxWeeks = 3` (M1W1, M1W2, M2W1) and `MaxWeeks = 4` (+M2W2), `Modes = 3`, `HasPrevPlanModes = {TRUE, FALSE}`, `SwitchModeSameDay`, `RerunSameDay`, `HistoricalBackfill` | Calendar date ISO strings mapped to monotonic week integers `1..MaxWeeks` with `MonthOf(w) = IF w <= 2 THEN 1 ELSE 2` (exact equivalence class for intra-month vs monthly-boundary triggers). |

## Solver choice
TLC explicit-state BFS with `--coverage` (7,202 distinct states primary / 29,738 distinct states scale — exhaustive, zero-approximation, completes in 22–41s). Helper operators (`Sum4`, `DistributeResidual`, `AbsorbRem`, `NormIv`, `WrapMonthlyResult`) are factored to keep TLC's `-coverage` AST `CostModelCreator` linear in operator depth.

## Concurrency derived from the runtime (not the source file)
`fundconnect-bot plan` is a oneshot CLI / Friday `09:15 HKT` timer job (`deploy/fundconnect-plan.service`, `cli.py:382-454`) running sequentially per invocation (no multi-threaded in-process writer). However, across invocations, an operator or automation may: (a) re-run the same `asof` on the same day, (b) switch `--allocator-mode` on the same `asof`, or (c) run an older historical `--asof` against the default `--state-dir state`. All three cross-invocation interleavings are explicitly modeled.
