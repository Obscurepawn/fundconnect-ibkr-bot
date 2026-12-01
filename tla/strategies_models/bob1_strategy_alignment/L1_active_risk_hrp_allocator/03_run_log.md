# 03_run_log — L1_ActiveRiskHrpAllocator

## Pre-Fix Evidence (`L1_ActiveRiskHrpAllocator.tla` v1 — Candidate `L1-A`)
```bash
TLC_TIMEOUT=30 bash ~/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh \
  tla/strategies_models/bob1_strategy_alignment/L1_active_risk_hrp_allocator/02_models/L1_ActiveRiskHrpAllocator.tla \
  --det --fast-jit
```

| cfg | distinct states | generated | depth | time | result |
|---|---|---|---|---|---|
| `L1_ActiveRiskHrpAllocator.cfg` (v1 pre-fix) | 237 (stopped at violation) | 330 | 5 | 1s | **VIOLATION**: `ModePreservationAndPriorBound` & `PitCausalityAndBackfillSafety` (`backfill_clobbered = TRUE`, `Candidate L1-A`) |

## Post-Fix Verification (`L1_ActiveRiskHrpAllocator_v2.tla` — Fix `L1-A`)
```bash
# Primary (--det --coverage --fast-jit)
bash ~/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh \
  tla/strategies_models/bob1_strategy_alignment/L1_active_risk_hrp_allocator/02_models/L1_ActiveRiskHrpAllocator_v2.tla \
  --det --coverage --fast-jit

# Scale (TLC_WORKERS=4 --coverage)
TLC_WORKERS=4 bash ~/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh \
  tla/strategies_models/bob1_strategy_alignment/L1_active_risk_hrp_allocator/02_models/L1_ActiveRiskHrpAllocator_v2.tla \
  tla/strategies_models/bob1_strategy_alignment/L1_active_risk_hrp_allocator/02_models/L1_ActiveRiskHrpAllocator_v2_scale.cfg \
  --coverage
```

| cfg | distinct states | generated | depth | time | result |
|---|---|---|---|---|---|
| `L1_ActiveRiskHrpAllocator_v2.cfg` (primary, `--det --coverage`) | 7,202 | 31,370 | 10 | 41s | **PASS** (7/7 invariants, 0 deadlocks, 7/7 actions) |
| `L1_ActiveRiskHrpAllocator_v2_scale.cfg` (scale, `workers=4 --coverage`) | 29,738 | 146,637 | 14 | 22s | **PASS** (7/7 invariants, 0 deadlocks, 7/7 actions) |

## TLC action coverage (`--coverage`)

### Primary (`L1_ActiveRiskHrpAllocator_v2.cfg`)
- `Init`: `2:2`
- `EvalWeekPlan`: `624:5,352`
- `RerunSameDay`: `1,116:2,184`
- `SwitchModeSameDay`: `492:4,896`
- `HistoricalBackfill`: `2,136:12,168`
- `CommitAndContinue`: `2,832:4,368`
- `Terminate`: `0:2,400` (stutter action; 2,400 terminal hits)
- **Dead actions: 0**

### Scale (`L1_ActiveRiskHrpAllocator_v2_scale.cfg`)
- `Init`: `2:2`
- `EvalWeekPlan`: `1,777:28,110`
- `RerunSameDay`: `7,587:11,620`
- `SwitchModeSameDay`: `1,166:21,144`
- `HistoricalBackfill`: `6,900:62,235`
- `CommitAndContinue`: `12,306:17,430`
- `Terminate`: `0:6,096`
- Non-vacuous invariant branch hits (scale): `ActiveRiskNoRattrayOverflow` (`19,824`), `ActiveRiskMathAndDeCashTrap` (`5,940`, incl. `CASH_TRAP_HK` `last_w_act_hrp.hk_etf < last_w_raw_hrp.hk_etf` = `3,108`), `ModePreservationAndPriorBound` `prior.valid` (`10,800`), `ZeroLeverageAndStrictBounds` `alloc_shy > 0` (`1,260`).
- **Dead actions: 0**

## Companion L0 Re-Verification (after line-number sync & Fix `L1-A`)
- `L0_Bob1StrategyAlignment_v2.cfg` (`--det --fast-jit`): `4,242` distinct / `9,122` generated, depth `8`, `4s` — **PASS** (7/7 invariants, 0 deadlocks).

## Wall-clock runtime
- Pre-fix v1 reproduction: `1s`
- Post-fix v2 primary (`--det --coverage`): `41s`
- Post-fix v2 scale (`workers=4 --coverage`): `22s`
