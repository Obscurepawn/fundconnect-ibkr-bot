# TODO — bob1_strategy_alignment

Actionable digest for this ladder (`strategies_models/bob1_strategy_alignment`). Last updated: 2026-11-27.

## Next action
- `L0_bob1_invariants_and_lifecycle` is closed (`L0_Bob1StrategyAlignment_v2`), Candidate `L0-A` retired as `retired(fixed)`, all 7 invariants verified across primary (`4,242` distinct) and scale (`53,402` distinct) cfgs with `5/5` action coverage (`0` dead actions), and `anchors.lock` clean (`0 changed`). Ready for independent adversarial review (`bob1-tla-reviewer`).

## Open — needs action
(none)

## Watch — may have drifted
- Historical v1 spec `L0_Bob1StrategyAlignment.tla` and `00_input.md` / `04_counterexamples.md` / `05_output.md` are **intentionally frozen** as pre-fix evidence for Candidate `L0-A`; `anchors.lock` tracks live `L0_Bob1StrategyAlignment_v2.tla`.

## Closed — for reference
| Level | Verdict | Summary |
|---|---|---|
| `L0_bob1_invariants_and_lifecycle` (`L0-A`) | `retired(fixed, validated by L0_Bob1StrategyAlignment_v2)` | Caught monthly-boundary same-day re-run `bob1_allocation_state.json` loss & 3% drift-band bypass when `previous_plan=None` (`composite.py:539-551, 814-822`); fixed via O(1) shallow `AllocationState.prior_state` (`portfolio_alloc.py:402-475, 887-947`) + `prior_allocation_state()` unwrap (`composite.py:520-570`) + JSON record canonicalization (`composite.py:677-690`). Verified `7/7` invariants PASS across `4,242` distinct primary / `53,402` distinct scale states (`5/5` actions). |
