# TODO — bob1_strategy_alignment

Actionable digest for this ladder (`strategies_models/bob1_strategy_alignment`). Last updated: 2026-12-01.

## Next action
- `L0_bob1_invariants_and_lifecycle` (`L0_Bob1StrategyAlignment_v2`, synced 2026-12-01) and `L1_active_risk_hrp_allocator` (`L1_ActiveRiskHrpAllocator_v2`, validated 2026-12-01) are both closed with Candidates `L0-A` and `L1-A` retired as `retired(fixed)`. All `7/7` invariants verified across primary (`7,202` distinct) and scale (`29,738` distinct) cfgs with `7/7` action coverage (`0` dead actions) and `anchors.lock` clean (`0 changed`). Ready for independent adversarial review.

## Open — needs action
(none)

## Watch — may have drifted
- Historical v1 specs `L0_Bob1StrategyAlignment.tla` and `L1_ActiveRiskHrpAllocator.tla` are **intentionally frozen** as pre-fix evidence for Candidates `L0-A` and `L1-A`; `anchors.lock` tracks live `_v2` specs.

## Closed — for reference
| Level | Verdict | Summary |
|---|---|---|
| `L0_bob1_invariants_and_lifecycle` (`L0-A`) | `retired(fixed, validated by L0_Bob1StrategyAlignment_v2)` | Caught monthly-boundary same-day re-run `bob1_allocation_state.json` loss & 3% drift-band bypass when `previous_plan=None`; fixed via O(1) shallow `AllocationState.prior_state` + `prior_allocation_state()` unwrap + JSON record canonicalization. Verified `7/7` invariants PASS across `4,242` distinct primary / `53,402` distinct scale states (`5/5` actions). |
| `L1_active_risk_hrp_allocator` (`L1-A`) | `retired(fixed, validated by L1_ActiveRiskHrpAllocator_v2)` | Caught intra-month out-of-order historical backfill (`asof = W1 < live_hist_last = W2`, cross-mode `hrp_strategic`) clobbering live `active_risk_hrp` `bob1_allocation_state.json`; fixed via `is_live_or_newer` on-disk `bob1_sleeve_history.json` date guard (`composite.py:816-861`) + regression test. Verified `7/7` invariants PASS across `7,202` distinct primary / `29,738` distinct scale states (`7/7` actions, `0` dead actions). |
