# 03_run_log — L4_BidirectionalFxAndSettlement

## Run 1 — Primary Configuration (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L4_BidirectionalFxAndSettlement.tla L4_BidirectionalFxAndSettlement.cfg --det`
- Constants: `Rate = 8`, `MinFxDeadband = 3`, `FxSlipFeeHkd = 1`, `CollateralExcess = 10`, `MaxDay = 4`, `FullFaultMatrix = FALSE`, all 8 scenarios.
- Result: **PASS** (exit 0; zero invariant violations; zero deadlocks).
- Metrics: `14` initial states, **`7,614` states generated**, **`5,774` distinct states**, depth **`16`**, elapsed **`1s`** (optimistic FP collision prob `5.8E-13`).
- Invariants checked: `TypeOK`, `NoMarginBorrowingUSD`, `NoMarginBorrowingHKD`, `NoDuplicateFxConversion`, `NoBuyOverspendAfterFx`, `FxDeadbandHonored`, `ZeroDeadlock`, plus TLC native `CHECK_DEADLOCK TRUE`.

## Run 2 — High-Effort Scale Configuration (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L4_BidirectionalFxAndSettlement.tla L4_BidirectionalFxAndSettlement_scale.cfg --det`
- Constants: `Rate = 10`, `MinFxDeadband = 3`, `FxSlipFeeHkd = 2`, `CollateralExcess = 25`, `MaxDay = 5`, `FullFaultMatrix = TRUE` (full `allow_fx x fxconv_ok` fault matrix across all 8 scenarios).
- Result: **PASS** (exit 0; zero invariant violations; zero deadlocks).
- Metrics: `32` initial states, **`10,076` states generated**, **`7,840` distinct states**, depth **`17`**, elapsed **`1s`** (optimistic FP collision prob `9.5E-13`).

## Run 3 — Action Coverage Gate Across All Configs (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/coverage.sh L4_BidirectionalFxAndSettlement.tla --all-cfgs --det`
- Result: **PASS** — **all `25 / 25` actions fired (`0` dead actions)** in BOTH `L4_BidirectionalFxAndSettlement.cfg` and `L4_BidirectionalFxAndSettlement_scale.cfg`:
  - `Init` (14 / 32), `LoadAndPhaseASkip` (500 / 704), `LoadAndPhaseAFill` (105 / 108), `LoadAndPhaseAStayWorking` (105 / 108), `FxSkipBelowDeadband` (293 / 416), `FxSkipAlreadyDoneOrWorking` (219 / 246), `FxReserveWhenNotAllowed` (44 / 62), `FxBlockedByZeroMarginGuard` (49 / 70), `FxSubmitFilledFxconv` (58 / 63), `FxSubmitFilledIdealpro` (47 / 63), `FxSubmitWorking` (105 / 126), `FxSubmitRejected` (105 / 126), `SaveFxCheckpointAndContinue` (210 / 252), `CrashBeforeFxCheckpoint` (16 / 28), `CrashAfterFxCheckpoint` (12 / 12), `PhaseBExecute` (551 / 740), `InterRunFxFills` (98 / 122), `InterRunFxCancels` (121 / 142), `InterRunAdvanceDay` (200 / 326), `StartRun2Market` (318 / 480), `StartRun2FxOnly` (273 / 300), `FinishToSettling` (423 / 486), `ClearNextDay` (1,721 / 2,590), `SettlingFxResolves` (187 / 238), `Terminate` (0 distinct, 382 / 470 generated).

## Run 4 — Post-Fix `L4_BidirectionalFxAndSettlement_v2` Primary (Fix `R-FX-1`, `FxFeeUsd = 1`) (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L4_BidirectionalFxAndSettlement_v2.tla L4_BidirectionalFxAndSettlement_v2.cfg --det`
- Constants: `Rate = 8`, `MinFxDeadband = 3`, `FxFeeUsd = 1`, `FxSlipFeeHkd = 1`, `CollateralExcess = 10`, `MaxDay = 4`, `FullFaultMatrix = FALSE`, all 9 scenarios (adding `US_AUTO_FX_FEE_BOUNDARY` `R-FX-1` rounding+commission boundary witness).
- Result: **PASS** (exit 0; zero invariant violations; zero deadlocks; Review Finding `R-FX-1` retired as `retired(fixed)`).
- Metrics: `15` initial states, **`7,644` states generated**, **`5,795` distinct states**, depth **`16`**, elapsed **`1s`**.
- Coverage (`coverage.sh L4_BidirectionalFxAndSettlement_v2.tla L4_BidirectionalFxAndSettlement_v2.cfg --det`): **all `25 / 25` actions fired (`0` dead actions)**.

## Run 5 — Post-Fix `L4_BidirectionalFxAndSettlement_v2` Scale (Fix `R-FX-1`, `FxFeeUsd = 2`) (2026-11-27)
- Command: `bash /home/obscure/.gemini/config/skills/vibe-tla/scripts/run_tlc.sh L4_BidirectionalFxAndSettlement_v2.tla L4_BidirectionalFxAndSettlement_v2_scale.cfg --det`
- Constants: `Rate = 10`, `MinFxDeadband = 3`, `FxFeeUsd = 2`, `FxSlipFeeHkd = 2`, `CollateralExcess = 25`, `MaxDay = 5`, `FullFaultMatrix = TRUE`, all 9 scenarios.
- Result: **PASS** (exit 0; zero invariant violations; zero deadlocks).
- Metrics: `36` initial states, **`9,416` states generated**, **`7,284` distinct states**, depth **`17`**, elapsed **`1s`**.
- Coverage (`coverage.sh L4_BidirectionalFxAndSettlement_v2.tla L4_BidirectionalFxAndSettlement_v2_scale.cfg --det`): **all `25 / 25` actions fired (`0` dead actions)**.
