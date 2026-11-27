# TODO — ibkr_rebalance

Actionable digest for this ladder (`execution_models/ibkr_rebalance`). Auto-maintained by
check / advance / review / fix / sync / resume; per-level detail lives in the `L{n}_{slug}/`
folders, findings are canonical in `../../MEMORY.md`. Last updated: 2026-11-27.

## Next action
- All 5 levels of `execution_models/ibkr_rebalance` (`L0`–`L4`) are closed, re-anchored (`0 changed`), and validated with `0` violations and `0` zero-coverage actions. Ready for independent adversarial review (`bob1-tla-reviewer`).

## Open — needs action
(none)

## Planned — not built yet
(none)

## Watch — may have drifted
- Historical v1 specs (`L0_GapSizingAndHkex.tla`, `L1_TwsWalkLimitAndRaces.tla`, `L2_TwoPhaseCashSettlement.tla`, `L3_CrashRetryIdempotency.tla`, `L4_BidirectionalFxAndSettlement.tla`) and their `00_input.md` / `04_counterexamples.md` / `05_output.md` files are **intentionally frozen** as pre-fix historical evidence; `anchors.lock` tracks live `*_v2.tla` (`L0..L4`).

## Closed — for reference
| Level | Verdict | Summary |
|---|---|---|
| `L0_gap_sizing_and_hkex` | `PASS` | Re-anchored `L0_GapSizingAndHkex_v2.tla` (2026-11-27); verified 5/5 invariants across 14,047 primary / 112,383 scale distinct states (14/14 actions covered). |
| `L1_tws_walk_limit_and_races` | `retired(fixed, validated by L1_TwsWalkLimitAndRaces_v2)` | Re-anchored 2026-11-27; 6/6 invariants PASS across 1,326 primary / 1,422 scale distinct states (20/20 actions covered). |
| `L2_two_phase_cash_settlement` | `retired(fixed, validated by L2_TwoPhaseCashSettlement_v2)` | Re-anchored 2026-11-27; `L2-A` & `L2-B2` fixed, `L2-B1` refuted per R6 on one-way path (and closed in `L4` for bidirectional auto-FX); 4/4 invariants PASS across 49 primary / 81 scale distinct states (12/12 actions covered). |
| `L3_crash_retry_idempotency` | `retired(fixed, validated by L3_CrashRetryIdempotency_v2)` | Re-anchored 2026-11-27; `L3-A..D` fixed; 5/5 invariants PASS across 2,452 primary / 3,678 scale distinct states (18/18 actions covered). |
| `L4_bidirectional_fx_and_settlement` | `retired(fixed, validated by L4_BidirectionalFxAndSettlement_v2)` | Bidirectional `USD <-> HKD` auto-FX (`execute_market_rebalance` + `execute_fx_rebalance_only`), `R-FX-1` `_compute_usd_fx_required` USD rounding+commission guard (`FxFeeUsd`), `min_fx_rebalance_usd` deadband, `FXCONV -> IDEALPRO` fallback + Virtual FX exclusion, `ZERO_MARGIN_FX_GUARD` / `ZERO_MARGIN_HKD_FX_GUARD`, `T+2` unsettled FX isolation (`L2-B1` & `require_settled_hkd`), Phase B cash reservation, and crash-before/after-FX-checkpoint retry idempotency; 7/7 invariants + deadlock check PASS across 5,795 primary / 7,284 scale distinct states (25/25 actions covered). |
