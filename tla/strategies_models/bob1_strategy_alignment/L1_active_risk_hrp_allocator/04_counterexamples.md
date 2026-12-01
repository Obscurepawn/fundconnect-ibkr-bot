# 04_counterexamples — L1_ActiveRiskHrpAllocator

> STATUS: **RETIRED (FIXED, VALIDATED BY `L1_ActiveRiskHrpAllocator_v2`)**.
> Pre-fix evidence is frozen in `02_models/L1_ActiveRiskHrpAllocator.tla`; post-fix exhaustive proof is in `02_models/L1_ActiveRiskHrpAllocator_v2.tla` (0 violations across 7,202 primary / 29,738 scale distinct states).

## Candidate `L1-A` — Historical Backfill Clobbers Live Intra-Month `bob1_allocation_state.json`

### Trace (from actual TLC output on `L1_ActiveRiskHrpAllocator.tla`, `--det`)
| step | `week` | `phase` | `disk_hist_last` | `active_mode` | `disk_alloc` (`mode`, `eval_month`, `eval_asof`) | `backfill_clobbered` | action |
|---|---|---|---|---|---|---|---|
| 1 | `0` | `EVAL_WEEK` | `0` | `"NONE"` | `valid=FALSE` | `FALSE` | `Init` |
| 2 | `1` | `AFTER_EVAL` | `1` | `"active_risk_hrp"` | `("active_risk_hrp", M1, 1)` | `FALSE` | `EvalWeekPlan` (M1W1, `INITIALIZED`) |
| 3 | `1` | `EVAL_WEEK` | `1` | `"active_risk_hrp"` | `("active_risk_hrp", M1, 1)` | `FALSE` | `CommitAndContinue` |
| 4 | `2` | `AFTER_EVAL` | `2` | `"active_risk_hrp"` | `("active_risk_hrp", M1, 1)` | `FALSE` | `EvalWeekPlan` (M1W2, `RETAINED_INTRA_MONTH`) |
| 5 | `2` | `AFTER_EVAL` | `2` | `"active_risk_hrp"` | **`("hrp_strategic", M1, 1)`** | **`TRUE`** | `HistoricalBackfill` (`bf_w=1`, `bf_mode="hrp_strategic"`) |

### What it shows
After Week 1 initializes `active_risk_hrp` (`last_eval_asof = 1`) and Week 2 advances live state intra-month (`RETAINED_INTRA_MONTH`, advancing `bob1_sleeve_history.json` `last_date` to `2` while `bob1_allocation_state.json` keeps `last_eval_asof = 1`), an out-of-order historical inspection/backfill for `asof = 1` under `hrp_strategic` pointing at the live `state_dir` passes `existing_alloc.last_eval_asof (1) <= target_asof (1)` and **overwrites `state/bob1_allocation_state.json` with `allocator_mode = "hrp_strategic"`**.

### Root cause (verified in Python code and reproduced by RED unit test)
In pre-fix `src/fundconnect_bot/strategies/composite.py:841-849`:
- `bob1_sleeve_history.json` was guarded by `target_asof >= history_store.last_date`, protecting sleeve history.
- `bob1_allocation_state.json` ONLY checked `existing_alloc.last_eval_asof <= target_asof.isoformat()`. Because `compute_bob1_monthly_allocation` leaves `last_eval_asof` pinned to the monthly boundary (`W1`) during `RETAINED_INTRA_MONTH` (`W2`), `W1 <= W1` evaluated `True` even though `state_dir` had already progressed to `W2`.
- Reproduced directly in Python via `tests/test_bob1_strategies.py::test_l1a_regression_historical_backfill_cannot_clobber_intra_month_allocation_state`: RED run confirmed live `active_risk_hrp` (`us_sqm=0.41870129`, `hk_etf=0.10705468`) was silently overwritten on disk by `hrp_strategic` (`us_sqm=0.31969983`, `hk_etf=0.18276614`).

### Triage (`LESSONS.md` R1–R5)
- **Denotation (R1.1)**: `existing_alloc.last_eval_asof` denotes the *monthly boundary evaluation date*, NOT the live high-water date of `state_dir` (which is `bob1_sleeve_history.json`'s `last_date`).
- **Witness (R1.2)**: Semantic data loss — both `allocator_mode` and live `current_weights` (`+10 pp` divergence on `us_sqm`/`hk_etf`) were clobbered on disk.
- **Omitted obligations (R1.3)**: Checked `cli.py` and `composite.py` — CLI defaults `--state-dir state` for ALL `plan` runs including `--asof <past_date>`, so the trace is directly reachable by normal CLI usage.
- **Classification**: **Confirmed -> Retired (`fixed`, validated by `L1_ActiveRiskHrpAllocator_v2`)**.

### Fix (`Fix L1-A`)
In `src/fundconnect_bot/strategies/composite.py:816-861`: read on-disk `existing_hist_last = SleeveHistoryStore.load(hist_path).last_date` (when present), compute `is_live_or_newer = existing_hist_last is None or target_asof >= existing_hist_last`, and require `is_live_or_newer` before persisting BOTH `bob1_sleeve_history.json` AND `bob1_allocation_state.json`. Verified GREEN in `pytest` and PASS in `L1_ActiveRiskHrpAllocator_v2` (0 violations across 29,738 distinct scale states).
