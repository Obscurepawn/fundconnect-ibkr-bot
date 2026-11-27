# 01_reasoning — L4_BidirectionalFxAndSettlement

## Modeling strategy & code-faithful abstractions
1. **Exact IBKR clearing-day ledger (`tests/fake_tws_server.py:524-548`)**:
   - Rather than approximating `SettledCash` as `cleared` alone (which misses future-dated unmatched outflows), we model a rolling 2-day settlement queue `pend_usd, pend_hkd \in [1..2 -> Int]` alongside `cleared_usd, cleared_hkd`.
   - `BrokerTotal(ccy) = cleared + pend[1] + pend[2]`.
   - `BrokerMinPath(ccy) = Min3(cleared, cleared + pend[1], cleared + pend[1] + pend[2])`, which is algebraically identical to `cleared - max(0, -pend[1], -(pend[1] + pend[2]))` (`tests/fake_tws_server.py:537-547`).
   - `BrokerSettled(ccy) = Max0(BrokerMinPath(ccy))`.
   - `BrokerAvailUsd = BrokerTotalUsd + CollateralExcess` (`+10` in primary, `+25` in scale) so the model proves zero-margin safety NEVER relies on margin-inflated `AvailableFunds`.
   - US equity trades settle `T+1` (`pend_usd[1]`), while SEHK equity trades and bidirectional `USD.HKD` spot FX settle `T+2` (`pend_usd[2]`, `pend_hkd[2]`).

2. **Scaled exact integer units**:
   - `1 USD unit ≈ $10k USD`; `Rate = 8` (primary) / `10` (scale) HKD units per USD unit; `MinFxDeadband = 3` (`≈ $25k USD`); `FxSlipFeeHkd = 1` (primary) / `2` (scale) capturing worst-case HKD limit slippage + `hk_fx_fee_buffer_bps` + minimum commission floor (`policy.py:310-322`).
   - Filled `HKD -> USD` debits the full worst-case `HkdFxRequired(usd_amt) = usd_amt * Rate + FxSlipFeeHkd`, proving zero HKD margin borrowing even under worst-case limit fill + commission.

3. **Verbatim two-snapshot cash flow (`policy.py:1371-1372, 1456-1728`)**:
   - `LoadAndPhaseA*` records both `pre_{total,settled,avail}` (before Phase A) and `after_sells_{total,set,avail}` (after Phase A, before FX), plus consistent pre-sell `(snap_us_eq, snap_hk_eq)` matching `policy.py:1311-1312, 1394-1402, 1526-1534`.
   - `PhaseA` covers all three outcomes (`LoadAndPhaseASkip`, `LoadAndPhaseAFill`, `LoadAndPhaseAStayWorking` with `realized_sell = 0`).
   - `FX_EVAL` branches across every live policy path: below-deadband `NONE`, `fx_done_in_state \/ fx_open_working` deduplication + working reserve, `allow_fx = FALSE` reservation, `ZERO_MARGIN_FX_GUARD` / `ZERO_MARGIN_HKD_FX_GUARD` block + reservation, `FXCONV` immediate fill, `FXCONV Error 200 -> IDEALPRO` fallback fill (creating `virtual_fx_usd` which `get_positions()` filters out), `SUBMITTED (WORKING)` acceptance, and `REJECTED` (no intent persistence, cash reserved from Phase B).
   - `AFTER_FX` models all three checkpoint/crash paths: normal `SaveFxCheckpointAndContinue`, `CrashBeforeFxCheckpoint` (crash after broker accepts FX and BEFORE `save_execution_state`), and `CrashAfterFxCheckpoint` (crash after `save_execution_state` and BEFORE Phase B).

4. **8-scenario bidirectional verification matrix**:
   - `US_AUTO_FX_SETTLED`: Settled USD + Phase A US sell -> `USD -> HKD` (`FXCONV` vs `IDEALPRO`, `FILLED`/`WORKING`/`REJECTED`, crash before/after checkpoint, Run 2 market retry or `execute_fx_rebalance_only`).
   - `US_AUTO_FX_UNSETTLED_GUARD`: `0` cleared USD + Phase A US sell (`T+1` unsettled) -> `ZERO_MARGIN_FX_GUARD` blocks `USD -> HKD` on `Day 0` & reserves USD from Phase B -> `Day 0 -> Day 1` clearing -> Run 2 `execute_fx_rebalance_only` succeeds on `Day 1`.
   - `US_BELOW_DEADBAND`: `USD -> HKD` need `2 < 3` -> `NONE`, zero FX submitted.
   - `HK_AUTO_FX_MATCHED_T2`: Cleared HKD + Phase A SEHK sell (`T+2` matched!) -> `ZERO_MARGIN_HKD_FX_GUARD` allows same-session `T+2` SEHK sell to fund `T+2` `HKD -> USD` FX -> Phase B capped cleanly (`Day 2` net `>= 0`).
   - `HK_AUTO_FX_INSUFFICIENT_GUARD`: Cleared HKD `8` + unsettled `T+2` HKD `+32` (`total=40, settled=8 < 33`) -> `ZERO_MARGIN_HKD_FX_GUARD` blocks `HKD -> USD` on `Day 0` & reserves HKD -> `Day 0 -> Day 2` clearing -> Run 2 `execute_fx_rebalance_only` succeeds on `Day 2` (settles `Day 4`).
   - `HK_BELOW_DEADBAND`: `HKD -> USD` need `2 < 3` -> `NONE`, zero FX submitted.
   - `CROSS_LEG_HK_TO_US_ISOLATION`: Run 1 `execute_fx_rebalance_only` (`HKD -> USD` settling `T+2`) -> Run 2 `execute_market_rebalance(US)` on `Day 0` (`L2-B1` isolates unsettled `T+2` FX USD from `T+1` US buys!) OR after `Day 2` clearing (buys succeed with zero margin).
   - `STANDALONE_FX_ONLY_USD_TO_HKD`: Run 1 `execute_fx_rebalance_only` (`USD -> HKD`, with fill/working/crash) -> Run 2 `execute_market_rebalance(US)` verifying shared `state_path` / `fx_intent_id` / `reqAllOpenOrders` deduplication and Phase B working-FX reservation.

5. **Why `CrashBeforeFxCheckpoint` still satisfies `NoDuplicateFxConversion` under `auto_fx_rebalance`**:
   - If Run 1's FX order stayed `WORKING` on TWS and crashed before `save_execution_state`, Run 2's `reqAllOpenOrders()` sees `fx_open_working = TRUE` and skips duplicate FX while reserving its cash from Phase B.
   - If Run 1's FX order ALREADY `FILLED` on TWS and crashed before `save_execution_state`, Run 2's fresh `broker.get_cash()` already reflects the post-FX USD/HKD balances, so `compute_cross_currency_fx_need` computes imbalance `< MinFxDeadband` (`"NONE"`, `0`) and submits zero duplicate FX.
   - If Run 1's `WORKING` FX order was canceled by TWS before Run 2, zero fills occurred so Run 2 executes the sole fill cleanly.
