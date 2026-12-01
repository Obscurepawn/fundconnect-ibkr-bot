# 06_notes — L1_ActiveRiskHrpAllocator

## Summary
Formal verification of Blind-Lockbox-promoted F2 (`active_risk_hrp` / `CS1_ActiveRisk_HRP`, 3 DOF) in `/home/obscure/fundconnect-ibkr-bot`:
1. TLC (`L1_ActiveRiskHrpAllocator.tla` v1) discovered real bug **`Candidate L1-A`** in `1s` (depth 5): during intra-month retention (`W2` retains `W1` monthly weights with `last_eval_asof = W1` while `bob1_sleeve_history.json` advances `last_date = W2`), running an out-of-order historical `--asof W1 --allocator-mode hrp_strategic` against the live `state_dir` bypassed `existing_alloc.last_eval_asof <= target_asof` and overwrote live `active_risk_hrp` state on disk (`+10 pp` live allocation corruption).
2. Reproduced RED in Python (`test_l1a_regression_historical_backfill_cannot_clobber_intra_month_allocation_state`), fixed in `src/fundconnect_bot/strategies/composite.py:816-861` (`is_live_or_newer` checking on-disk `bob1_sleeve_history.json` `last_date`), verified GREEN in `pytest`, and exhaustively proved **7/7 invariants + 0 deadlocks + 0 dead actions** in `L1_ActiveRiskHrpAllocator_v2.tla` (`7,202` primary / `29,738` scale distinct states).
