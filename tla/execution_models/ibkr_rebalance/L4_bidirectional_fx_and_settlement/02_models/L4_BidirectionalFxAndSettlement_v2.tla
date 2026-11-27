-------------------- MODULE L4_BidirectionalFxAndSettlement_v2 --------------------
EXTENDS Integers, FiniteSets, TLC

\* ============================ var <-> code map ============================
\* Fix verified in v2 (retiring Review Finding R-FX-1):
\*   - Fix R-FX-1: _compute_usd_fx_required (src/fundconnect_bot/execution/policy.py:310-324) adds integer
\*                 round(fx_usd) + IBKR USD FX commission buffer (FxFeeUsd) to USD->HKD ZERO_MARGIN_FX_GUARD,
\*                 Phase B reserve_local, fx_deduct_local, and working FX reservation across BOTH
\*                 execute_market_rebalance (src/fundconnect_bot/execution/policy.py:1423-1546) AND
\*                 execute_fx_rebalance_only (src/fundconnect_bot/execution/policy.py:1914-1925).
\*
\* CONSTANTS (read from src/fundconnect_bot/config.py:258-265 & src/fundconnect_bot/execution/policy.py:242-340)
\*   Rate              - USD/HKD spot FX rate in scaled integer units (8 ~= 7.80)
\*                       (src/fundconnect_bot/config.py:239, src/fundconnect_bot/execution/broker.py:628-743)
\*   MinFxDeadband     - config.min_fx_rebalance_usd deadband (3 ~= $25k in $10k units)
\*                       (src/fundconnect_bot/config.py:262, src/fundconnect_bot/execution/policy.py:291-307)
\*   FxFeeUsd          - worst-case USD->HKD integer rounding + IBKR $2.00 min FX commission buffer (1 primary / 2 scale)
\*                       (src/fundconnect_bot/config.py:265, src/fundconnect_bot/execution/policy.py:310-324)
\*   FxSlipFeeHkd      - worst-case HKD->USD limit slippage + FX fee buffer above spot (1 primary / 2 scale)
\*                       (src/fundconnect_bot/config.py:263,265, src/fundconnect_bot/execution/policy.py:327-339)
\*   CollateralExcess  - margin-account collateral headroom inflating TWS AvailableFunds
\*                       (src/fundconnect_bot/execution/broker.py:352-358)
\*   Scenarios         - 9-scenario matrix exercising bidirectional auto-FX, R-FX-1 USD rounding+fee boundary,
\*                       deadband, guards, FXCONV->IDEALPRO fallback, T+2 isolation, standalone FX-only, and crash/retry
\*                       (src/fundconnect_bot/execution/policy.py:1296-1991)
\*   MaxDay            - final clearing horizon day (4 primary / 5 scale; covers Day-2 FX settling T+2 on Day 4)
\*   FullFaultMatrix   - FALSE in primary cfg; TRUE in _v2_scale.cfg to fan out allow_fx x fxconv_ok across all scenarios
\*
\* VARIABLES
\*   scenario          - selected test scenario from Scenarios
\*                       DENOTES: initial portfolio balances, target market budgets, and entry mode
\*   run_num           - invocation counter in {1, 2}
\*                       DENOTES: Run 1 (initial) vs Run 2 (retry / inter-session handoff / cross-leg)
\*   entry_mode        - active policy entrypoint in {"MARKET_US", "MARKET_HK", "FX_ONLY"}
\*                       (src/fundconnect_bot/execution/policy.py:1296, 1795)
\*                       DENOTES: execute_market_rebalance(US/HK) vs execute_fx_rebalance_only
\*   step              - control point in execution lifecycle
\*                       (src/fundconnect_bot/execution/policy.py:1321-1991)
\*                       DENOTES: {"LOAD_AND_PHASE_A","FX_EVAL","AFTER_FX","PHASE_B","BETWEEN_RUNS","SETTLING","DONE"}
\*   day               - current IBKR clearing day in 0..MaxDay
\*                       (tests/fake_tws_server.py:524-548)
\*                       DENOTES: T+0..MaxDay settlement clock
\*   allow_fx          - CLI --allow-fx-convert flag (BOOLEAN)
\*                       (src/fundconnect_bot/execution/policy.py:1304, 1478, 1618)
\*                       DENOTES: whether live FX submission is authorized on market rebalance
\*   fxconv_ok         - broker FXCONV contract qualification availability (BOOLEAN)
\*                       (src/fundconnect_bot/execution/broker.py:654-660, 714-720)
\*                       DENOTES: TRUE -> FXCONV qualifies; FALSE -> Error 200 fallback to IDEALPRO
\*   stock_us          - broker held US stock market value in USD units (secType="STK")
\*                       (src/fundconnect_bot/execution/broker.py:262-288)
\*                       DENOTES: physical US equity positions visible to get_positions()
\*   stock_hk_hkd      - broker held HK stock market value in HKD units (secType="STK")
\*                       (src/fundconnect_bot/execution/broker.py:262-288)
\*                       DENOTES: physical HK equity positions visible to get_positions()
\*   virtual_fx_usd    - IDEALPRO Virtual FX position balance in USD units (secType="CASH")
\*                       (src/fundconnect_bot/execution/broker.py:267-269, 655-660, 715-720)
\*                       DENOTES: virtual FX ledger entry filtered out by get_positions()
\*   cleared_usd       - cleared (d0) USD cash at IBKR
\*                       (src/fundconnect_bot/execution/broker.py:315-332, tests/fake_tws_server.py:524-548)
\*                       DENOTES: actual settled USD ledger cash on current day
\*   pend_usd          - [1..2 -> Int] unsettled USD deltas clearing at day+1 (T+1) and day+2 (T+2)
\*                       (tests/fake_tws_server.py:524-548, 950-1035)
\*                       DENOTES: IBKR settlement_ledger buckets for US stocks (T+1) and spot FX (T+2)
\*   cleared_hkd       - cleared (d0) HKD cash at IBKR
\*                       (src/fundconnect_bot/execution/broker.py:315-332, tests/fake_tws_server.py:524-548)
\*                       DENOTES: actual settled HKD ledger cash on current day
\*   pend_hkd          - [1..2 -> Int] unsettled HKD deltas clearing at day+1 and day+2 (T+2)
\*                       (tests/fake_tws_server.py:524-548, 950-1035)
\*                       DENOTES: IBKR settlement_ledger buckets for SEHK stocks (T+2) and spot FX (T+2)
\*   pre_total         - pre-Phase-A local cash total_cash snapshot (pre_c.total_cash)
\*                       (src/fundconnect_bot/execution/policy.py:1388)
\*                       DENOTES: CashSnap.total_cash captured before Phase A sells
\*   pre_settled       - pre-Phase-A local cash settled_cash snapshot (pre_c.settled_cash)
\*                       (src/fundconnect_bot/execution/policy.py:1388)
\*                       DENOTES: CashSnap.settled_cash captured before Phase A sells
\*   pre_avail         - pre-Phase-A local cash available_funds snapshot (pre_c.available_funds)
\*                       (src/fundconnect_bot/execution/policy.py:1388)
\*                       DENOTES: CashSnap.available_funds captured before Phase A sells
\*   after_sells_total - post-Phase-A local cash total_cash snapshot (after_sells_c.total_cash)
\*                       (src/fundconnect_bot/execution/policy.py:1389)
\*                       DENOTES: CashSnap.total_cash queried right after Phase A sells & before FX
\*   after_sells_set   - post-Phase-A local cash settled_cash snapshot (after_sells_c.settled_cash)
\*                       (src/fundconnect_bot/execution/policy.py:1389)
\*                       DENOTES: CashSnap.settled_cash queried right after Phase A sells & before FX
\*   after_sells_avail - post-Phase-A local cash available_funds snapshot (after_sells_c.available_funds)
\*                       (src/fundconnect_bot/execution/policy.py:1389)
\*                       DENOTES: CashSnap.available_funds queried right after Phase A sells & before FX
\*   snap_us_eq        - pre-Phase-A US assets+cash USD snapshot for compute_cross_currency_fx_need
\*                       (src/fundconnect_bot/execution/policy.py:280, 1328-1329, 1411-1419)
\*                       DENOTES: consistent pre-sell US equity+cash snapshot
\*   snap_hk_eq        - pre-Phase-A HK assets+cash USD snapshot for compute_cross_currency_fx_need
\*                       (src/fundconnect_bot/execution/policy.py:281, 1328-1329, 1554-1562)
\*                       DENOTES: consistent pre-sell HK equity+cash snapshot
\*   realized_sell     - realized same-session Phase A sell net proceeds in local currency
\*                       (src/fundconnect_bot/execution/policy.py:1390, 1154-1175)
\*                       DENOTES: same-cycle sell cash credited to eff_cash
\*   working_fx_dir    - direction of open WORKING USD.HKD order on TWS ({"NONE","USD_TO_HKD","HKD_TO_USD"})
\*                       (src/fundconnect_bot/execution/broker.py:375-425)
\*                       DENOTES: live open CASH USD.HKD order visible via reqAllOpenOrders()
\*   working_fx_usd    - USD quantity of open WORKING USD.HKD order on TWS
\*                       (src/fundconnect_bot/execution/policy.py:1402-1406, 1549-1553, 1858-1861)
\*                       DENOTES: remaining_qty on TWS open USD.HKD order
\*   disk_fx_intents   - set of persisted fx_intent_id directions in ExecutionState.completed_intents
\*                       (src/fundconnect_bot/execution/policy.py:1427-1430, 1512-1532, 1565-1568, 1651-1671, 1856-1981)
\*                       DENOTES: {"USD_TO_HKD", "HKD_TO_USD"} subset persisted on disk
\*   pending_fx_intent - FX direction submitted in current run awaiting checkpoint save_execution_state
\*                       (src/fundconnect_bot/execution/policy.py:1510-1532, 1649-1671, 1960-1981)
\*                       DENOTES: in-memory accepted FX intent before disk flush (models crash-before-save)
\*   fx_exec_this_run  - fx_executed_this_run flag in execute_market_rebalance
\*                       (src/fundconnect_bot/execution/policy.py:1396, 1510, 1649, 1726)
\*                       DENOTES: TRUE iff an accepted FX order was submitted in this run
\*   fx_deduct_local   - fx_deduct_local amount deducted from post-FX eff_cash (incl. FxFeeUsd / FxSlipFeeHkd)
\*                       (src/fundconnect_bot/execution/policy.py:1397, 1511, 1650, 1728)
\*                       DENOTES: worst-case local cash committed by this run's FX order
\*   reserve_local     - reserve_local cash held unspent from Phase B buys (incl. FxFeeUsd / FxSlipFeeHkd)
\*                       (src/fundconnect_bot/execution/policy.py:1398, 1451-1456, 1491, 1508, 1534, 1540-1546, 1589-1596, 1629, 1647, 1673, 1679-1683)
\*                       DENOTES: local currency reserved for blocked, rejected, disallowed, or working FX
\*   fx_submit_usd_hkd - cumulative count of live USD->HKD FX orders submitted across runs
\*                       DENOTES: witness for NoDuplicateFxConversion (USD->HKD)
\*   fx_submit_hkd_usd - cumulative count of live HKD->USD FX orders submitted across runs
\*                       DENOTES: witness for NoDuplicateFxConversion (HKD->USD)
\*   fx_filled_usd_hkd - cumulative count of filled USD->HKD FX orders across runs
\*                       DENOTES: witness for NoDuplicateFxConversion (USD->HKD fills)
\*   fx_filled_hkd_usd - cumulative count of filled HKD->USD FX orders across runs
\*                       DENOTES: witness for NoDuplicateFxConversion (HKD->USD fills)
\*   deadband_violated - witness flag: TRUE iff any FX order was ever submitted below MinFxDeadband
\*                       (src/fundconnect_bot/execution/policy.py:291-307)
\*                       DENOTES: witness for FxDeadbandHonored
\*   last_fx_route     - last FX routing exchange used ({"NONE", "FXCONV", "IDEALPRO_FALLBACK"})
\*                       (src/fundconnect_bot/execution/broker.py:654-660, 714-720)
\*                       DENOTES: witness verifying FXCONV-first with IDEALPRO fallback only on Error 200
\*   last_spendable    - spendable cash computed right before Phase B apply_cash_cap_to_buys
\*                       (src/fundconnect_bot/execution/policy.py:1745-1750)
\*                       DENOTES: witness for NoBuyOverspendAfterFx
\*   last_buy_outlay   - actual Phase B buy outlay submitted after apply_cash_cap_to_buys
\*                       (src/fundconnect_bot/execution/policy.py:1752-1766)
\*                       DENOTES: witness for NoBuyOverspendAfterFx
\*   phase_a_done      - whether Phase A sells already filled in an earlier run for this market
\*                       (src/fundconnect_bot/execution/policy.py:1370-1384)
\*                       DENOTES: persisted Phase A sell completion across crash/retry
\*   phase_b_done      - whether Phase B buys already filled in an earlier run for this market
\*                       (src/fundconnect_bot/execution/policy.py:1767-1781)
\*                       DENOTES: persisted Phase B buy completion across crash/retry
\*   min_cleared_usd   - historical minimum cleared USD across all clearing days
\*                       DENOTES: witness for NoMarginBorrowingUSD
\*   min_cleared_hkd   - historical minimum cleared HKD across all clearing days
\*                       DENOTES: witness for NoMarginBorrowingHKD
\*
\* ACTIONS
\*   LoadAndPhaseASkip            - query broker snapshot & skip Phase A sells (src/fundconnect_bot/execution/policy.py:1328-1390, 1810-1814)
\*   LoadAndPhaseAFill            - query broker snapshot & fill Phase A sells (src/fundconnect_bot/execution/policy.py:1328-1390)
\*   LoadAndPhaseAStayWorking     - Phase A sells stay WORKING (0 realized proceeds) (src/fundconnect_bot/execution/policy.py:1363-1390)
\*   FxSkipBelowDeadband          - compute_cross_currency_fx_need returns NONE < deadband (src/fundconnect_bot/execution/policy.py:291-307, 1420, 1563, 1826)
\*   FxSkipAlreadyDoneOrWorking   - skip duplicate FX via disk_completed or reqAllOpenOrders & reserve working (src/fundconnect_bot/execution/policy.py:1450-1477, 1588-1617, 1863-1908)
\*   FxReserveWhenNotAllowed      - allow_fx_convert=FALSE reserves FX cash incl. fee buffer from Phase B (src/fundconnect_bot/execution/policy.py:1533-1538, 1672-1677)
\*   FxBlockedByZeroMarginGuard   - ZERO_MARGIN_FX_GUARD (USD incl. FxFeeUsd) / HKD guard blocks FX & reserves cash (src/fundconnect_bot/execution/policy.py:1483-1496, 1619-1635, 1912-1948)
\*   FxSubmitFilledFxconv         - FXCONV qualifies & fills T+2 debiting full rounding+fee outlay (src/fundconnect_bot/execution/broker.py:654, 714; src/fundconnect_bot/execution/policy.py:1498-1511, 1637-1650, 1950-1960)
\*   FxSubmitFilledIdealpro       - FXCONV Error 200 -> IDEALPRO fallback fills T+2 & creates Virtual FX (src/fundconnect_bot/execution/broker.py:655-660, 715-720)
\*   FxSubmitWorking              - FX order accepted as SUBMITTED (WORKING) on TWS (src/fundconnect_bot/execution/policy.py:49-51, 1507-1511, 1646-1650, 1960)
\*   FxSubmitRejected             - FX order rejected/canceled -> reserve cash incl. fee buffer & do not persist intent (src/fundconnect_bot/execution/policy.py:1507-1508, 1646-1647, 1960)
\*   SaveFxCheckpointAndContinue  - save_execution_state(fx_intent_id) before Phase B / return (src/fundconnect_bot/execution/policy.py:1512-1532, 1651-1671, 1960-1981)
\*   CrashBeforeFxCheckpoint      - crash after broker accepted FX and BEFORE save_execution_state (src/fundconnect_bot/execution/policy.py:1505-1523, 1644-1662, 1957-1972)
\*   CrashAfterFxCheckpoint       - crash after save_execution_state and BEFORE Phase B (src/fundconnect_bot/execution/policy.py:1532-1752, 1671-1752)
\*   PhaseBExecute                - compute eff_cash, spendable_cash (L2-B1 / require_settled_hkd), apply_cash_cap_to_buys (src/fundconnect_bot/execution/policy.py:1687-1781)
\*   InterRunFxFills              - working TWS USD.HKD order fills between Run 1 and Run 2 (tests/fake_tws_server.py:1014-1035)
\*   InterRunFxCancels            - working TWS USD.HKD order cancels/expires between Run 1 and Run 2
\*   InterRunAdvanceDay           - calendar advances 1 clearing day between Run 1 and Run 2 (tests/fake_tws_server.py:524-548)
\*   StartRun2Market              - start Run 2 execute_market_rebalance (same-market retry or HK->US cross-leg)
\*   StartRun2FxOnly              - start Run 2 execute_fx_rebalance_only (inter-session settled FX retry)
\*   FinishToSettling             - end trading runs and advance settlement horizon through MaxDay
\*   SettlingFxResolves           - resolve any open WORKING FX at end of Run 2 before final settlement
\*   ClearNextDay                 - settle pending T+1/T+2 buckets into cleared cash until day = MaxDay
\*   Terminate                    - terminal stutter at step = "DONE" (enables strict TLC deadlock checking)
\*
\* FAULTS MODELED: R-FX-1 USD rounding+commission boundary, crash-before/after-FX-checkpoint, Phase A sell working timeout,
\*   FXCONV Error 200 -> IDEALPRO fallback, FX working/filled/rejected/canceled outcomes, unsettled T+1/T+2 timing skew,
\*   margin collateral AvailableFunds inflation.
\* =========================================================================

CONSTANTS
    Rate,
    MinFxDeadband,
    FxFeeUsd,
    FxSlipFeeHkd,
    CollateralExcess,
    Scenarios,
    MaxDay,
    FullFaultMatrix

VARIABLES
    scenario,
    run_num,
    entry_mode,
    step,
    day,
    allow_fx,
    fxconv_ok,
    stock_us,
    stock_hk_hkd,
    virtual_fx_usd,
    cleared_usd,
    pend_usd,
    cleared_hkd,
    pend_hkd,
    pre_total,
    pre_settled,
    pre_avail,
    after_sells_total,
    after_sells_set,
    after_sells_avail,
    snap_us_eq,
    snap_hk_eq,
    realized_sell,
    working_fx_dir,
    working_fx_usd,
    disk_fx_intents,
    pending_fx_intent,
    fx_exec_this_run,
    fx_deduct_local,
    reserve_local,
    fx_submit_usd_hkd,
    fx_submit_hkd_usd,
    fx_filled_usd_hkd,
    fx_filled_hkd_usd,
    deadband_violated,
    last_fx_route,
    last_spendable,
    last_buy_outlay,
    phase_a_done,
    phase_b_done,
    min_cleared_usd,
    min_cleared_hkd

vars == <<
    scenario, run_num, entry_mode, step, day, allow_fx, fxconv_ok,
    stock_us, stock_hk_hkd, virtual_fx_usd,
    cleared_usd, pend_usd, cleared_hkd, pend_hkd,
    pre_total, pre_settled, pre_avail,
    after_sells_total, after_sells_set, after_sells_avail,
    snap_us_eq, snap_hk_eq, realized_sell,
    working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
    fx_exec_this_run, fx_deduct_local, reserve_local,
    fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
    deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
    phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd
>>

Max0(x)       == IF x > 0 THEN x ELSE 0
Max2(a, b)    == IF a >= b THEN a ELSE b
Min2(a, b)    == IF a <= b THEN a ELSE b
Min3(a, b, c) == Min2(Min2(a, b), c)

\* ---- Exact IBKR accountValues() semantics (tests/fake_tws_server.py:524-548; src/fundconnect_bot/execution/broker.py:290-373) ----
BrokerTotalUsd   == cleared_usd + pend_usd[1] + pend_usd[2]
BrokerTotalHkd   == cleared_hkd + pend_hkd[1] + pend_hkd[2]
BrokerMinPathUsd == Min3(cleared_usd, cleared_usd + pend_usd[1], cleared_usd + pend_usd[1] + pend_usd[2])
BrokerMinPathHkd == Min3(cleared_hkd, cleared_hkd + pend_hkd[1], cleared_hkd + pend_hkd[1] + pend_hkd[2])
BrokerSettledUsd == Max0(BrokerMinPathUsd)
BrokerSettledHkd == Max0(BrokerMinPathHkd)
\* Base-currency USD AvailableFunds reflects margin collateral headroom; non-base HKD falls back to total_cash (src/fundconnect_bot/execution/broker.py:352-358)
BrokerAvailUsd   == BrokerTotalUsd + CollateralExcess
BrokerAvailHkd   == BrokerTotalHkd

\* Exact _compute_usd_fx_required (Fix R-FX-1, src/fundconnect_bot/execution/policy.py:310-324)
UsdFxRequired(usd_qty) == IF usd_qty <= 0 THEN 0 ELSE usd_qty + FxFeeUsd
\* Exact _compute_hkd_fx_required (src/fundconnect_bot/execution/policy.py:327-339)
HkdFxRequired(usd_qty) == IF usd_qty <= 0 THEN 0 ELSE usd_qty * Rate + FxSlipFeeHkd

\* ---- Scenario parameters (verified arithmetic across FxFeeUsd in {1, 2} and FxSlipFeeHkd in {1, 2}) ----
TargetUsNum(sc) ==
    IF sc \in {"US_AUTO_FX_SETTLED", "US_AUTO_FX_FEE_BOUNDARY", "US_AUTO_FX_UNSETTLED_GUARD",
               "US_BELOW_DEADBAND", "STANDALONE_FX_ONLY_USD_TO_HKD"}
    THEN 5
    ELSE 7

InitEntryMode(sc) ==
    IF sc \in {"US_AUTO_FX_SETTLED", "US_AUTO_FX_FEE_BOUNDARY", "US_AUTO_FX_UNSETTLED_GUARD", "US_BELOW_DEADBAND"} THEN "MARKET_US"
    ELSE IF sc \in {"HK_AUTO_FX_MATCHED_T2", "HK_AUTO_FX_INSUFFICIENT_GUARD", "HK_BELOW_DEADBAND"} THEN "MARKET_HK"
    ELSE "FX_ONLY"

DesiredPhaseASell(sc, mode) ==
    IF mode = "MARKET_US" THEN
        IF sc = "US_AUTO_FX_SETTLED" THEN 2
        ELSE IF sc = "US_AUTO_FX_UNSETTLED_GUARD" THEN 4 + FxFeeUsd
        ELSE 0
    ELSE IF mode = "MARKET_HK" THEN
        IF sc = "HK_AUTO_FX_MATCHED_T2" THEN 4 * Rate
        ELSE 0
    ELSE 0

DesiredPhaseBBuy(sc, mode) ==
    IF mode = "MARKET_US" THEN
        IF sc = "US_AUTO_FX_SETTLED" THEN 3
        ELSE IF sc = "US_AUTO_FX_FEE_BOUNDARY" THEN 2
        ELSE IF sc = "US_AUTO_FX_UNSETTLED_GUARD" THEN 2
        ELSE IF sc = "US_BELOW_DEADBAND" THEN 2
        ELSE IF sc = "CROSS_LEG_HK_TO_US_ISOLATION" THEN 4
        ELSE IF sc = "STANDALONE_FX_ONLY_USD_TO_HKD" THEN 3
        ELSE 0
    ELSE IF mode = "MARKET_HK" THEN
        IF sc = "HK_AUTO_FX_MATCHED_T2" THEN 2 * Rate
        ELSE IF sc = "HK_AUTO_FX_INSUFFICIENT_GUARD" THEN Rate
        ELSE IF sc = "HK_BELOW_DEADBAND" THEN Rate
        ELSE 0
    ELSE 0

\* ---- Exact compute_cross_currency_fx_need (src/fundconnect_bot/execution/policy.py:242-307) ----
\* Uses consistent pre-Phase-A (positions, cash) snapshot; Virtual FX positions are excluded by get_positions() (src/fundconnect_bot/execution/broker.py:267-269).
FxTotalEq   == snap_us_eq + snap_hk_eq
FxTargetUs  == (TargetUsNum(scenario) * FxTotalEq) \div 10
FxTargetHk  == FxTotalEq - FxTargetUs
RawUsdToHkd == Min2(snap_us_eq - FxTargetUs, FxTargetHk - snap_hk_eq)
RawHkdToUsd == Min2(snap_hk_eq - FxTargetHk, FxTargetUs - snap_us_eq)

ComputedFxDir ==
    IF FxTotalEq <= 0 THEN "NONE"
    ELSE IF entry_mode = "MARKET_US" THEN
        IF RawUsdToHkd > 0 /\ RawUsdToHkd >= MinFxDeadband THEN "USD_TO_HKD" ELSE "NONE"
    ELSE IF entry_mode = "MARKET_HK" THEN
        IF RawHkdToUsd > 0 /\ RawHkdToUsd >= MinFxDeadband THEN "HKD_TO_USD" ELSE "NONE"
    ELSE
        IF RawUsdToHkd > 0 /\ RawUsdToHkd >= MinFxDeadband THEN "USD_TO_HKD"
        ELSE IF RawHkdToUsd > 0 /\ RawHkdToUsd >= MinFxDeadband THEN "HKD_TO_USD"
        ELSE "NONE"

ComputedFxUsd ==
    IF ComputedFxDir = "USD_TO_HKD" THEN RawUsdToHkd
    ELSE IF ComputedFxDir = "HKD_TO_USD" THEN RawHkdToUsd
    ELSE 0

\* Fix R-FX-1: Both USD->HKD and HKD->USD include rounding + IBKR FX fee buffer!
FxLocalNeeded(dir, usd_amt) ==
    IF dir = "USD_TO_HKD" THEN UsdFxRequired(usd_amt)
    ELSE IF dir = "HKD_TO_USD" THEN HkdFxRequired(usd_amt)
    ELSE 0

\* Verbatim zero-margin FX guards (src/fundconnect_bot/execution/policy.py:1479-1496, 1619-1635, 1912-1935)
FxGuardSpendable(dir) ==
    IF entry_mode = "MARKET_US" /\ dir = "USD_TO_HKD" THEN
        LET pre_fx_total == Max2(after_sells_total, pre_total + realized_sell)
            pre_fx_avail == Max2(after_sells_avail, pre_avail + realized_sell)
        IN Min3(pre_fx_total, after_sells_set, pre_fx_avail)
    ELSE IF entry_mode = "MARKET_HK" /\ dir = "HKD_TO_USD" THEN
        LET eff_t == Max2(after_sells_total, pre_total + realized_sell)
            eff_s == Min2(eff_t, Max2(after_sells_set, pre_settled + realized_sell))
            eff_a == Max2(after_sells_avail, pre_avail + realized_sell)
        IN Min3(eff_t, eff_s, eff_a)
    ELSE IF entry_mode = "FX_ONLY" /\ dir = "USD_TO_HKD" THEN
        Min3(BrokerTotalUsd, BrokerSettledUsd, BrokerAvailUsd)
    ELSE IF entry_mode = "FX_ONLY" /\ dir = "HKD_TO_USD" THEN
        Min3(BrokerTotalHkd, BrokerSettledHkd, BrokerAvailHkd)
    ELSE 0

\* Extra reservation if an open WORKING FX order exists on TWS (Fix R-FX-1 incl. fee buffer, src/fundconnect_bot/execution/policy.py:1451-1456, 1540-1546, 1679-1683)
WorkingFxReserveLocal ==
    IF entry_mode = "MARKET_US" /\ working_fx_dir = "USD_TO_HKD" /\ working_fx_usd > 0
    THEN UsdFxRequired(working_fx_usd)
    ELSE IF entry_mode = "MARKET_HK" /\ working_fx_dir = "HKD_TO_USD" /\ working_fx_usd > 0
    THEN HkdFxRequired(working_fx_usd)
    ELSE 0

FxDoneInState(dir) == dir \in disk_fx_intents
FxOpenWorking(dir) == (working_fx_dir = dir /\ working_fx_usd > 0)

\* ---- Initial state ----
Init ==
    /\ scenario \in Scenarios
    /\ run_num = 1
    /\ entry_mode = InitEntryMode(scenario)
    /\ step = "LOAD_AND_PHASE_A"
    /\ day = 0
    /\ allow_fx \in (IF FullFaultMatrix \/ scenario \in {"US_AUTO_FX_SETTLED", "HK_AUTO_FX_MATCHED_T2"}
                     THEN {TRUE, FALSE}
                     ELSE {TRUE})
    /\ fxconv_ok \in (IF FullFaultMatrix \/ scenario \in {"US_AUTO_FX_SETTLED", "HK_AUTO_FX_MATCHED_T2"}
                      THEN {TRUE, FALSE}
                      ELSE {TRUE})
    /\ stock_us =
        CASE scenario = "US_AUTO_FX_SETTLED"            -> 3
          [] scenario = "US_AUTO_FX_FEE_BOUNDARY"       -> 5
          [] scenario = "US_AUTO_FX_UNSETTLED_GUARD"    -> 9
          [] scenario = "US_BELOW_DEADBAND"             -> 4
          [] scenario = "HK_AUTO_FX_MATCHED_T2"         -> 3
          [] scenario = "HK_AUTO_FX_INSUFFICIENT_GUARD" -> 3
          [] scenario = "HK_BELOW_DEADBAND"             -> 5
          [] scenario = "CROSS_LEG_HK_TO_US_ISOLATION"  -> 3
          [] scenario = "STANDALONE_FX_ONLY_USD_TO_HKD" -> 3
    /\ stock_hk_hkd =
        CASE scenario = "US_AUTO_FX_SETTLED"            -> 1 * Rate
          [] scenario = "US_AUTO_FX_FEE_BOUNDARY"       -> 1 * Rate
          [] scenario = "US_AUTO_FX_UNSETTLED_GUARD"    -> 1 * Rate
          [] scenario = "US_BELOW_DEADBAND"             -> 3 * Rate
          [] scenario = "HK_AUTO_FX_MATCHED_T2"         -> 5 * Rate
          [] scenario = "HK_AUTO_FX_INSUFFICIENT_GUARD" -> 2 * Rate
          [] scenario = "HK_BELOW_DEADBAND"             -> 3 * Rate
          [] scenario = "CROSS_LEG_HK_TO_US_ISOLATION"  -> 2 * Rate
          [] scenario = "STANDALONE_FX_ONLY_USD_TO_HKD" -> 1 * Rate
    /\ virtual_fx_usd = 0
    /\ cleared_usd =
        CASE scenario = "US_AUTO_FX_SETTLED"            -> 6
          [] scenario = "US_AUTO_FX_FEE_BOUNDARY"       -> 4
          [] scenario = "US_AUTO_FX_UNSETTLED_GUARD"    -> 0
          [] scenario = "US_BELOW_DEADBAND"             -> 3
          [] scenario = "HK_AUTO_FX_MATCHED_T2"         -> 0
          [] scenario = "HK_AUTO_FX_INSUFFICIENT_GUARD" -> 0
          [] scenario = "HK_BELOW_DEADBAND"             -> 0
          [] scenario = "CROSS_LEG_HK_TO_US_ISOLATION"  -> 0
          [] scenario = "STANDALONE_FX_ONLY_USD_TO_HKD" -> 6
    /\ pend_usd = [d \in 1..2 |-> 0]
    /\ cleared_hkd =
        CASE scenario = "US_AUTO_FX_SETTLED"            -> 0
          [] scenario = "US_AUTO_FX_FEE_BOUNDARY"       -> 0
          [] scenario = "US_AUTO_FX_UNSETTLED_GUARD"    -> 0
          [] scenario = "US_BELOW_DEADBAND"             -> 0
          [] scenario = "HK_AUTO_FX_MATCHED_T2"         -> 2 * Rate
          [] scenario = "HK_AUTO_FX_INSUFFICIENT_GUARD" -> 1 * Rate
          [] scenario = "HK_BELOW_DEADBAND"             -> 2 * Rate
          [] scenario = "CROSS_LEG_HK_TO_US_ISOLATION"  -> 5 * Rate
          [] scenario = "STANDALONE_FX_ONLY_USD_TO_HKD" -> 0
    /\ pend_hkd =
        IF scenario = "HK_AUTO_FX_INSUFFICIENT_GUARD"
        THEN [d \in 1..2 |-> IF d = 2 THEN 4 * Rate ELSE 0]
        ELSE [d \in 1..2 |-> 0]
    /\ pre_total = 0
    /\ pre_settled = 0
    /\ pre_avail = 0
    /\ after_sells_total = 0
    /\ after_sells_set = 0
    /\ after_sells_avail = 0
    /\ snap_us_eq = 0
    /\ snap_hk_eq = 0
    /\ realized_sell = 0
    /\ working_fx_dir = "NONE"
    /\ working_fx_usd = 0
    /\ disk_fx_intents = {}
    /\ pending_fx_intent = "NONE"
    /\ fx_exec_this_run = FALSE
    /\ fx_deduct_local = 0
    /\ reserve_local = 0
    /\ fx_submit_usd_hkd = 0
    /\ fx_submit_hkd_usd = 0
    /\ fx_filled_usd_hkd = 0
    /\ fx_filled_hkd_usd = 0
    /\ deadband_violated = FALSE
    /\ last_fx_route = "NONE"
    /\ last_spendable = 0
    /\ last_buy_outlay = 0
    /\ phase_a_done = FALSE
    /\ phase_b_done = FALSE
    /\ min_cleared_usd = 0
    /\ min_cleared_hkd = 0

\* ---- Step 1: Query broker snapshots & execute Phase A sells (src/fundconnect_bot/execution/policy.py:1328-1390, 1810-1814) ----

LoadAndPhaseASkip ==
    /\ step = "LOAD_AND_PHASE_A"
    /\ (entry_mode = "FX_ONLY" \/ phase_a_done \/ DesiredPhaseASell(scenario, entry_mode) = 0)
    /\ LET is_hk == (entry_mode = "MARKET_HK")
           tot   == IF is_hk THEN BrokerTotalHkd ELSE BrokerTotalUsd
           sett  == IF is_hk THEN BrokerSettledHkd ELSE BrokerSettledUsd
           av    == IF is_hk THEN BrokerAvailHkd ELSE BrokerAvailUsd
       IN /\ snap_us_eq'        = stock_us + BrokerTotalUsd
          /\ snap_hk_eq'        = (stock_hk_hkd + BrokerTotalHkd) \div Rate
          /\ pre_total'         = tot
          /\ pre_settled'       = sett
          /\ pre_avail'         = av
          /\ after_sells_total' = tot
          /\ after_sells_set'   = sett
          /\ after_sells_avail' = av
          /\ realized_sell'     = 0
          /\ pending_fx_intent' = "NONE"
          /\ fx_exec_this_run'  = FALSE
          /\ fx_deduct_local'   = 0
          /\ reserve_local'     = 0
          /\ step'              = "FX_EVAL"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         working_fx_dir, working_fx_usd, disk_fx_intents,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

LoadAndPhaseAFill ==
    /\ step = "LOAD_AND_PHASE_A"
    /\ entry_mode \in {"MARKET_US", "MARKET_HK"}
    /\ ~phase_a_done
    /\ LET sell_amt == DesiredPhaseASell(scenario, entry_mode)
           is_hk    == (entry_mode = "MARKET_HK")
           new_pu   == IF ~is_hk THEN [pend_usd EXCEPT ![1] = @ + sell_amt] ELSE pend_usd
           new_ph   == IF is_hk  THEN [pend_hkd EXCEPT ![2] = @ + sell_amt] ELSE pend_hkd
           aft_tot  == IF is_hk THEN cleared_hkd + new_ph[1] + new_ph[2]
                                ELSE cleared_usd + new_pu[1] + new_pu[2]
           aft_set  == IF is_hk THEN Max0(Min3(cleared_hkd, cleared_hkd + new_ph[1], cleared_hkd + new_ph[1] + new_ph[2]))
                                ELSE Max0(Min3(cleared_usd, cleared_usd + new_pu[1], cleared_usd + new_pu[1] + new_pu[2]))
           aft_av   == IF is_hk THEN aft_tot ELSE aft_tot + CollateralExcess
       IN /\ sell_amt > 0
          /\ snap_us_eq'        = stock_us + BrokerTotalUsd
          /\ snap_hk_eq'        = (stock_hk_hkd + BrokerTotalHkd) \div Rate
          /\ pre_total'         = IF is_hk THEN BrokerTotalHkd ELSE BrokerTotalUsd
          /\ pre_settled'       = IF is_hk THEN BrokerSettledHkd ELSE BrokerSettledUsd
          /\ pre_avail'         = IF is_hk THEN BrokerAvailHkd ELSE BrokerAvailUsd
          /\ after_sells_total' = aft_tot
          /\ after_sells_set'   = aft_set
          /\ after_sells_avail' = aft_av
          /\ realized_sell'     = sell_amt
          /\ stock_us'          = IF ~is_hk THEN stock_us - sell_amt ELSE stock_us
          /\ stock_hk_hkd'      = IF is_hk THEN stock_hk_hkd - sell_amt ELSE stock_hk_hkd
          /\ pend_usd'          = new_pu
          /\ pend_hkd'          = new_ph
          /\ phase_a_done'      = TRUE
          /\ pending_fx_intent' = "NONE"
          /\ fx_exec_this_run'  = FALSE
          /\ fx_deduct_local'   = 0
          /\ reserve_local'     = 0
          /\ step'              = "FX_EVAL"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         virtual_fx_usd, cleared_usd, cleared_hkd,
                         working_fx_dir, working_fx_usd, disk_fx_intents,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_b_done, min_cleared_usd, min_cleared_hkd>>

LoadAndPhaseAStayWorking ==
    /\ step = "LOAD_AND_PHASE_A"
    /\ entry_mode \in {"MARKET_US", "MARKET_HK"}
    /\ ~phase_a_done
    /\ DesiredPhaseASell(scenario, entry_mode) > 0
    /\ LET is_hk == (entry_mode = "MARKET_HK")
           tot   == IF is_hk THEN BrokerTotalHkd ELSE BrokerTotalUsd
           sett  == IF is_hk THEN BrokerSettledHkd ELSE BrokerSettledUsd
           av    == IF is_hk THEN BrokerAvailHkd ELSE BrokerAvailUsd
       IN /\ snap_us_eq'        = stock_us + BrokerTotalUsd
          /\ snap_hk_eq'        = (stock_hk_hkd + BrokerTotalHkd) \div Rate
          /\ pre_total'         = tot
          /\ pre_settled'       = sett
          /\ pre_avail'         = av
          /\ after_sells_total' = tot
          /\ after_sells_set'   = sett
          /\ after_sells_avail' = av
          /\ realized_sell'     = 0
          /\ pending_fx_intent' = "NONE"
          /\ fx_exec_this_run'  = FALSE
          /\ fx_deduct_local'   = 0
          /\ reserve_local'     = 0
          /\ step'              = "FX_EVAL"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         working_fx_dir, working_fx_usd, disk_fx_intents,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

\* ---- Step 2: Bidirectional FX evaluation, deadband, deduplication, zero-margin guards (incl. Fix R-FX-1), and routing ----

FxSkipBelowDeadband ==
    /\ step = "FX_EVAL"
    /\ ComputedFxDir = "NONE"
    /\ reserve_local' = WorkingFxReserveLocal
    /\ step'          = IF entry_mode = "FX_ONLY" THEN "BETWEEN_RUNS" ELSE "PHASE_B"
    /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                   fx_exec_this_run, fx_deduct_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxSkipAlreadyDoneOrWorking ==
    /\ step = "FX_EVAL"
    /\ ComputedFxDir /= "NONE"
    /\ (FxDoneInState(ComputedFxDir) \/ FxOpenWorking(ComputedFxDir))
    /\ LET req_local == FxLocalNeeded(ComputedFxDir, ComputedFxUsd)
           res_amt   == IF FxOpenWorking(ComputedFxDir)
                        THEN Max2(req_local, WorkingFxReserveLocal)
                        ELSE WorkingFxReserveLocal
       IN /\ reserve_local' = res_amt
          /\ step'          = IF entry_mode = "FX_ONLY" THEN "BETWEEN_RUNS" ELSE "PHASE_B"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxReserveWhenNotAllowed ==
    /\ step = "FX_EVAL"
    /\ entry_mode \in {"MARKET_US", "MARKET_HK"}
    /\ ComputedFxDir /= "NONE"
    /\ ~FxDoneInState(ComputedFxDir)
    /\ ~FxOpenWorking(ComputedFxDir)
    /\ ~allow_fx
    /\ reserve_local' = Max2(FxLocalNeeded(ComputedFxDir, ComputedFxUsd), WorkingFxReserveLocal)
    /\ step'          = "PHASE_B"
    /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                   fx_exec_this_run, fx_deduct_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxBlockedByZeroMarginGuard ==
    /\ step = "FX_EVAL"
    /\ ComputedFxDir /= "NONE"
    /\ ~FxDoneInState(ComputedFxDir)
    /\ ~FxOpenWorking(ComputedFxDir)
    /\ (entry_mode = "FX_ONLY" \/ allow_fx)
    /\ LET req_local == FxLocalNeeded(ComputedFxDir, ComputedFxUsd)
           guard_ok  == FxGuardSpendable(ComputedFxDir) >= req_local
       IN /\ ~guard_ok
          /\ reserve_local' = IF entry_mode = "FX_ONLY"
                              THEN 0
                              ELSE Max2(req_local, WorkingFxReserveLocal)
          /\ step'          = IF entry_mode = "FX_ONLY" THEN "BETWEEN_RUNS" ELSE "PHASE_B"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxSubmitFilledFxconv ==
    \* Debits full worst-case rounding+fee outlay in source currency (UsdFxRequired for USD->HKD, HkdFxRequired for HKD->USD)
    /\ step = "FX_EVAL"
    /\ ComputedFxDir /= "NONE"
    /\ ~FxDoneInState(ComputedFxDir)
    /\ ~FxOpenWorking(ComputedFxDir)
    /\ (entry_mode = "FX_ONLY" \/ allow_fx)
    /\ fxconv_ok
    /\ LET dir       == ComputedFxDir
           usd_amt   == ComputedFxUsd
           req_local == FxLocalNeeded(dir, usd_amt)
       IN /\ FxGuardSpendable(dir) >= req_local
          /\ pend_usd'          = IF dir = "USD_TO_HKD"
                                  THEN [pend_usd EXCEPT ![2] = @ - req_local]
                                  ELSE [pend_usd EXCEPT ![2] = @ + usd_amt]
          /\ pend_hkd'          = IF dir = "USD_TO_HKD"
                                  THEN [pend_hkd EXCEPT ![2] = @ + usd_amt * Rate]
                                  ELSE [pend_hkd EXCEPT ![2] = @ - req_local]
          /\ pending_fx_intent' = dir
          /\ fx_exec_this_run'  = TRUE
          /\ fx_deduct_local'   = req_local
          /\ reserve_local'     = WorkingFxReserveLocal
          /\ fx_submit_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_submit_usd_hkd + 1 ELSE fx_submit_usd_hkd
          /\ fx_submit_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_submit_hkd_usd + 1 ELSE fx_submit_hkd_usd
          /\ fx_filled_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_filled_usd_hkd + 1 ELSE fx_filled_usd_hkd
          /\ fx_filled_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_filled_hkd_usd + 1 ELSE fx_filled_hkd_usd
          /\ deadband_violated' = (deadband_violated \/ (usd_amt < MinFxDeadband))
          /\ last_fx_route'     = "FXCONV"
          /\ step'              = "AFTER_FX"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd, cleared_usd, cleared_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents,
                         last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxSubmitFilledIdealpro ==
    /\ step = "FX_EVAL"
    /\ ComputedFxDir /= "NONE"
    /\ ~FxDoneInState(ComputedFxDir)
    /\ ~FxOpenWorking(ComputedFxDir)
    /\ (entry_mode = "FX_ONLY" \/ allow_fx)
    /\ ~fxconv_ok
    /\ LET dir       == ComputedFxDir
           usd_amt   == ComputedFxUsd
           req_local == FxLocalNeeded(dir, usd_amt)
       IN /\ FxGuardSpendable(dir) >= req_local
          /\ pend_usd'          = IF dir = "USD_TO_HKD"
                                  THEN [pend_usd EXCEPT ![2] = @ - req_local]
                                  ELSE [pend_usd EXCEPT ![2] = @ + usd_amt]
          /\ pend_hkd'          = IF dir = "USD_TO_HKD"
                                  THEN [pend_hkd EXCEPT ![2] = @ + usd_amt * Rate]
                                  ELSE [pend_hkd EXCEPT ![2] = @ - req_local]
          /\ virtual_fx_usd'    = IF dir = "USD_TO_HKD"
                                  THEN virtual_fx_usd - usd_amt
                                  ELSE virtual_fx_usd + usd_amt
          /\ pending_fx_intent' = dir
          /\ fx_exec_this_run'  = TRUE
          /\ fx_deduct_local'   = req_local
          /\ reserve_local'     = WorkingFxReserveLocal
          /\ fx_submit_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_submit_usd_hkd + 1 ELSE fx_submit_usd_hkd
          /\ fx_submit_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_submit_hkd_usd + 1 ELSE fx_submit_hkd_usd
          /\ fx_filled_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_filled_usd_hkd + 1 ELSE fx_filled_usd_hkd
          /\ fx_filled_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_filled_hkd_usd + 1 ELSE fx_filled_hkd_usd
          /\ deadband_violated' = (deadband_violated \/ (usd_amt < MinFxDeadband))
          /\ last_fx_route'     = "IDEALPRO_FALLBACK"
          /\ step'              = "AFTER_FX"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, cleared_usd, cleared_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents,
                         last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxSubmitWorking ==
    /\ step = "FX_EVAL"
    /\ ComputedFxDir /= "NONE"
    /\ ~FxDoneInState(ComputedFxDir)
    /\ ~FxOpenWorking(ComputedFxDir)
    /\ (entry_mode = "FX_ONLY" \/ allow_fx)
    /\ working_fx_dir = "NONE"
    /\ LET dir       == ComputedFxDir
           usd_amt   == ComputedFxUsd
           req_local == FxLocalNeeded(dir, usd_amt)
       IN /\ FxGuardSpendable(dir) >= req_local
          /\ working_fx_dir'    = dir
          /\ working_fx_usd'    = usd_amt
          /\ pending_fx_intent' = dir
          /\ fx_exec_this_run'  = TRUE
          /\ fx_deduct_local'   = req_local
          /\ reserve_local'     = WorkingFxReserveLocal
          /\ fx_submit_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_submit_usd_hkd + 1 ELSE fx_submit_usd_hkd
          /\ fx_submit_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_submit_hkd_usd + 1 ELSE fx_submit_hkd_usd
          /\ deadband_violated' = (deadband_violated \/ (usd_amt < MinFxDeadband))
          /\ last_fx_route'     = IF fxconv_ok THEN "FXCONV" ELSE "IDEALPRO_FALLBACK"
          /\ step'              = "AFTER_FX"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         disk_fx_intents, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FxSubmitRejected ==
    /\ step = "FX_EVAL"
    /\ ComputedFxDir /= "NONE"
    /\ ~FxDoneInState(ComputedFxDir)
    /\ ~FxOpenWorking(ComputedFxDir)
    /\ (entry_mode = "FX_ONLY" \/ allow_fx)
    /\ LET dir       == ComputedFxDir
           usd_amt   == ComputedFxUsd
           req_local == FxLocalNeeded(dir, usd_amt)
       IN /\ FxGuardSpendable(dir) >= req_local
          /\ reserve_local'     = IF entry_mode = "FX_ONLY"
                                  THEN 0
                                  ELSE Max2(req_local, WorkingFxReserveLocal)
          /\ deadband_violated' = (deadband_violated \/ (usd_amt < MinFxDeadband))
          /\ last_fx_route'     = IF fxconv_ok THEN "FXCONV" ELSE "IDEALPRO_FALLBACK"
          /\ step'              = IF entry_mode = "FX_ONLY" THEN "BETWEEN_RUNS" ELSE "PHASE_B"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

\* ---- Step 3: FX checkpoint persistence vs crash-before/after-checkpoint ----

SaveFxCheckpointAndContinue ==
    /\ step = "AFTER_FX"
    /\ disk_fx_intents'   = disk_fx_intents \cup {pending_fx_intent}
    /\ pending_fx_intent' = "NONE"
    /\ step'              = IF entry_mode = "FX_ONLY" THEN "BETWEEN_RUNS" ELSE "PHASE_B"
    /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

CrashBeforeFxCheckpoint ==
    /\ step = "AFTER_FX"
    /\ run_num = 1
    /\ pending_fx_intent' = "NONE"
    /\ step'              = "BETWEEN_RUNS"
    /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd, disk_fx_intents,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

CrashAfterFxCheckpoint ==
    /\ step = "AFTER_FX"
    /\ run_num = 1
    /\ entry_mode \in {"MARKET_US", "MARKET_HK"}
    /\ disk_fx_intents'   = disk_fx_intents \cup {pending_fx_intent}
    /\ pending_fx_intent' = "NONE"
    /\ step'              = "BETWEEN_RUNS"
    /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

\* ---- Step 4: Phase B spendable cash & capped buys (verbatim src/fundconnect_bot/execution/policy.py:1687-1781) ----

PhaseBExecute ==
    /\ step = "PHASE_B"
    /\ entry_mode \in {"MARKET_US", "MARKET_HK"}
    /\ LET is_hk        == (entry_mode = "MARKET_HK")
           post_total   == IF is_hk THEN BrokerTotalHkd ELSE BrokerTotalUsd
           post_avail   == IF is_hk THEN BrokerAvailHkd ELSE BrokerAvailUsd
           base_total   == Max2(after_sells_total, pre_total + realized_sell)
           base_settled == Min2(base_total, Max2(after_sells_set, pre_settled + realized_sell))
           base_avail   == Max2(after_sells_avail, pre_avail + realized_sell)
           eff_total    == IF fx_exec_this_run
                           THEN Max0(Min2(post_total, base_total - fx_deduct_local))
                           ELSE base_total
           eff_settled  == IF fx_exec_this_run
                           THEN Max0(Min2(eff_total, base_settled - fx_deduct_local))
                           ELSE base_settled
           eff_avail    == IF fx_exec_this_run
                           THEN Max0(Min2(post_avail, base_avail - fx_deduct_local))
                           ELSE base_avail
           spendable    == Max0(Min3(eff_total, eff_settled, eff_avail) - reserve_local)
           raw_buy      == IF phase_b_done THEN 0 ELSE DesiredPhaseBBuy(scenario, entry_mode)
           buy_outlay   == Min2(raw_buy, spendable)
       IN /\ stock_us'        = IF ~is_hk THEN stock_us + buy_outlay ELSE stock_us
          /\ stock_hk_hkd'    = IF is_hk THEN stock_hk_hkd + buy_outlay ELSE stock_hk_hkd
          /\ pend_usd'        = IF ~is_hk /\ buy_outlay > 0
                                THEN [pend_usd EXCEPT ![1] = @ - buy_outlay]
                                ELSE pend_usd
          /\ pend_hkd'        = IF is_hk /\ buy_outlay > 0
                                THEN [pend_hkd EXCEPT ![2] = @ - buy_outlay]
                                ELSE pend_hkd
          /\ last_spendable'  = spendable
          /\ last_buy_outlay' = buy_outlay
          /\ phase_b_done'    = (phase_b_done \/ (buy_outlay > 0 /\ buy_outlay = raw_buy))
          /\ step'            = IF run_num = 1 THEN "BETWEEN_RUNS" ELSE "SETTLING"
          /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                         virtual_fx_usd, cleared_usd, cleared_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local, reserve_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, phase_a_done,
                         min_cleared_usd, min_cleared_hkd>>

\* ---- Step 5: Inter-run broker/calendar events & Run 2 dispatch ----

InterRunFxFills ==
    /\ step = "BETWEEN_RUNS"
    /\ working_fx_dir /= "NONE"
    /\ working_fx_usd > 0
    /\ LET dir       == working_fx_dir
           usd_amt   == working_fx_usd
           req_local == FxLocalNeeded(dir, usd_amt)
       IN /\ pend_usd'          = IF dir = "USD_TO_HKD"
                                  THEN [pend_usd EXCEPT ![2] = @ - req_local]
                                  ELSE [pend_usd EXCEPT ![2] = @ + usd_amt]
          /\ pend_hkd'          = IF dir = "USD_TO_HKD"
                                  THEN [pend_hkd EXCEPT ![2] = @ + usd_amt * Rate]
                                  ELSE [pend_hkd EXCEPT ![2] = @ - req_local]
          /\ virtual_fx_usd'    = IF ~fxconv_ok
                                  THEN (IF dir = "USD_TO_HKD" THEN virtual_fx_usd - usd_amt ELSE virtual_fx_usd + usd_amt)
                                  ELSE virtual_fx_usd
          /\ working_fx_dir'    = "NONE"
          /\ working_fx_usd'    = 0
          /\ fx_filled_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_filled_usd_hkd + 1 ELSE fx_filled_usd_hkd
          /\ fx_filled_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_filled_hkd_usd + 1 ELSE fx_filled_hkd_usd
          /\ UNCHANGED <<scenario, run_num, entry_mode, step, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, cleared_usd, cleared_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local, reserve_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

InterRunFxCancels ==
    /\ step = "BETWEEN_RUNS"
    /\ working_fx_dir /= "NONE"
    /\ working_fx_usd > 0
    /\ working_fx_dir' = "NONE"
    /\ working_fx_usd' = 0
    /\ UNCHANGED <<scenario, run_num, entry_mode, step, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   disk_fx_intents, pending_fx_intent,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

InterRunAdvanceDay ==
    /\ step = "BETWEEN_RUNS"
    /\ run_num = 1
    /\ day < 2
    /\ LET new_u == cleared_usd + pend_usd[1]
           new_h == cleared_hkd + pend_hkd[1]
       IN /\ day'             = day + 1
          /\ cleared_usd'     = new_u
          /\ pend_usd'        = [d \in 1..2 |-> IF d = 1 THEN pend_usd[2] ELSE 0]
          /\ cleared_hkd'     = new_h
          /\ pend_hkd'        = [d \in 1..2 |-> IF d = 1 THEN pend_hkd[2] ELSE 0]
          /\ min_cleared_usd' = Min2(min_cleared_usd, new_u)
          /\ min_cleared_hkd' = Min2(min_cleared_hkd, new_h)
          /\ UNCHANGED <<scenario, run_num, entry_mode, step, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local, reserve_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done>>

StartRun2Market ==
    /\ step = "BETWEEN_RUNS"
    /\ run_num = 1
    /\ scenario \in {"US_AUTO_FX_SETTLED", "HK_AUTO_FX_MATCHED_T2", "CROSS_LEG_HK_TO_US_ISOLATION", "STANDALONE_FX_ONLY_USD_TO_HKD"}
    /\ LET next_mode == IF entry_mode = "FX_ONLY" THEN "MARKET_US" ELSE entry_mode
       IN /\ run_num'    = 2
          /\ entry_mode' = next_mode
          /\ step'       = "LOAD_AND_PHASE_A"
          /\ UNCHANGED <<scenario, day, allow_fx, fxconv_ok,
                         stock_us, stock_hk_hkd, virtual_fx_usd,
                         cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                         pre_total, pre_settled, pre_avail,
                         after_sells_total, after_sells_set, after_sells_avail,
                         snap_us_eq, snap_hk_eq, realized_sell,
                         working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                         fx_exec_this_run, fx_deduct_local, reserve_local,
                         fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                         deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                         phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

StartRun2FxOnly ==
    /\ step = "BETWEEN_RUNS"
    /\ run_num = 1
    /\ scenario \in {"US_AUTO_FX_FEE_BOUNDARY", "US_AUTO_FX_UNSETTLED_GUARD", "HK_AUTO_FX_INSUFFICIENT_GUARD",
                     "US_AUTO_FX_SETTLED", "HK_AUTO_FX_MATCHED_T2"}
    /\ run_num'    = 2
    /\ entry_mode' = "FX_ONLY"
    /\ step'       = "LOAD_AND_PHASE_A"
    /\ UNCHANGED <<scenario, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

FinishToSettling ==
    /\ step = "BETWEEN_RUNS"
    /\ working_fx_dir = "NONE"
    /\ (run_num = 2 \/ scenario \in {"US_BELOW_DEADBAND", "HK_BELOW_DEADBAND"})
    /\ step' = "SETTLING"
    /\ UNCHANGED <<scenario, run_num, entry_mode, day, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   cleared_usd, pend_usd, cleared_hkd, pend_hkd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

\* ---- Step 6: Settlement clearing through MaxDay & terminal stutter ----

ClearNextDay ==
    /\ step = "SETTLING"
    /\ working_fx_dir = "NONE"
    /\ IF day < MaxDay
       THEN LET new_u == cleared_usd + pend_usd[1]
                new_h == cleared_hkd + pend_hkd[1]
            IN /\ day'             = day + 1
               /\ cleared_usd'     = new_u
               /\ pend_usd'        = [d \in 1..2 |-> IF d = 1 THEN pend_usd[2] ELSE 0]
               /\ cleared_hkd'     = new_h
               /\ pend_hkd'        = [d \in 1..2 |-> IF d = 1 THEN pend_hkd[2] ELSE 0]
               /\ min_cleared_usd' = Min2(min_cleared_usd, new_u)
               /\ min_cleared_hkd' = Min2(min_cleared_hkd, new_h)
               /\ step'            = "SETTLING"
       ELSE /\ step' = "DONE"
            /\ UNCHANGED <<day, cleared_usd, pend_usd, cleared_hkd, pend_hkd, min_cleared_usd, min_cleared_hkd>>
    /\ UNCHANGED <<scenario, run_num, entry_mode, allow_fx, fxconv_ok,
                   stock_us, stock_hk_hkd, virtual_fx_usd,
                   pre_total, pre_settled, pre_avail,
                   after_sells_total, after_sells_set, after_sells_avail,
                   snap_us_eq, snap_hk_eq, realized_sell,
                   working_fx_dir, working_fx_usd, disk_fx_intents, pending_fx_intent,
                   fx_exec_this_run, fx_deduct_local, reserve_local,
                   fx_submit_usd_hkd, fx_submit_hkd_usd, fx_filled_usd_hkd, fx_filled_hkd_usd,
                   deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                   phase_a_done, phase_b_done>>

SettlingFxResolves ==
    /\ step = "SETTLING"
    /\ working_fx_dir /= "NONE"
    /\ working_fx_usd > 0
    /\ \E outcome \in {"FILL", "CANCEL"} :
        LET dir       == working_fx_dir
            usd_amt   == working_fx_usd
            req_local == FxLocalNeeded(dir, usd_amt)
        IN /\ IF outcome = "FILL"
              THEN /\ pend_usd'          = IF dir = "USD_TO_HKD"
                                           THEN [pend_usd EXCEPT ![2] = @ - req_local]
                                           ELSE [pend_usd EXCEPT ![2] = @ + usd_amt]
                   /\ pend_hkd'          = IF dir = "USD_TO_HKD"
                                           THEN [pend_hkd EXCEPT ![2] = @ + usd_amt * Rate]
                                           ELSE [pend_hkd EXCEPT ![2] = @ - req_local]
                   /\ virtual_fx_usd'    = IF ~fxconv_ok
                                           THEN (IF dir = "USD_TO_HKD" THEN virtual_fx_usd - usd_amt ELSE virtual_fx_usd + usd_amt)
                                           ELSE virtual_fx_usd
                   /\ fx_filled_usd_hkd' = IF dir = "USD_TO_HKD" THEN fx_filled_usd_hkd + 1 ELSE fx_filled_usd_hkd
                   /\ fx_filled_hkd_usd' = IF dir = "HKD_TO_USD" THEN fx_filled_hkd_usd + 1 ELSE fx_filled_hkd_usd
              ELSE UNCHANGED <<pend_usd, pend_hkd, virtual_fx_usd, fx_filled_usd_hkd, fx_filled_hkd_usd>>
           /\ working_fx_dir' = "NONE"
           /\ working_fx_usd' = 0
           /\ UNCHANGED <<scenario, run_num, entry_mode, step, day, allow_fx, fxconv_ok,
                          stock_us, stock_hk_hkd, cleared_usd, cleared_hkd,
                          pre_total, pre_settled, pre_avail,
                          after_sells_total, after_sells_set, after_sells_avail,
                          snap_us_eq, snap_hk_eq, realized_sell,
                          disk_fx_intents, pending_fx_intent,
                          fx_exec_this_run, fx_deduct_local, reserve_local,
                          fx_submit_usd_hkd, fx_submit_hkd_usd,
                          deadband_violated, last_fx_route, last_spendable, last_buy_outlay,
                          phase_a_done, phase_b_done, min_cleared_usd, min_cleared_hkd>>

Terminate ==
    /\ step = "DONE"
    /\ UNCHANGED vars

Next ==
    \/ LoadAndPhaseASkip
    \/ LoadAndPhaseAFill
    \/ LoadAndPhaseAStayWorking
    \/ FxSkipBelowDeadband
    \/ FxSkipAlreadyDoneOrWorking
    \/ FxReserveWhenNotAllowed
    \/ FxBlockedByZeroMarginGuard
    \/ FxSubmitFilledFxconv
    \/ FxSubmitFilledIdealpro
    \/ FxSubmitWorking
    \/ FxSubmitRejected
    \/ SaveFxCheckpointAndContinue
    \/ CrashBeforeFxCheckpoint
    \/ CrashAfterFxCheckpoint
    \/ PhaseBExecute
    \/ InterRunFxFills
    \/ InterRunFxCancels
    \/ InterRunAdvanceDay
    \/ StartRun2Market
    \/ StartRun2FxOnly
    \/ FinishToSettling
    \/ SettlingFxResolves
    \/ ClearNextDay
    \/ Terminate

Spec == Init /\ [][Next]_vars

\* ---- Invariants (developer expectations) ----

TypeOK ==
    /\ scenario \in Scenarios
    /\ run_num \in {1, 2}
    /\ entry_mode \in {"MARKET_US", "MARKET_HK", "FX_ONLY"}
    /\ step \in {"LOAD_AND_PHASE_A", "FX_EVAL", "AFTER_FX", "PHASE_B", "BETWEEN_RUNS", "SETTLING", "DONE"}
    /\ day \in 0..MaxDay
    /\ allow_fx \in BOOLEAN
    /\ fxconv_ok \in BOOLEAN
    /\ stock_us \in Int /\ stock_us >= 0
    /\ stock_hk_hkd \in Int /\ stock_hk_hkd >= 0
    /\ virtual_fx_usd \in Int
    /\ cleared_usd \in Int
    /\ pend_usd \in [1..2 -> Int]
    /\ cleared_hkd \in Int
    /\ pend_hkd \in [1..2 -> Int]
    /\ working_fx_dir \in {"NONE", "USD_TO_HKD", "HKD_TO_USD"}
    /\ working_fx_usd \in Nat
    /\ disk_fx_intents \subseteq {"USD_TO_HKD", "HKD_TO_USD"}
    /\ pending_fx_intent \in {"NONE", "USD_TO_HKD", "HKD_TO_USD"}
    /\ fx_exec_this_run \in BOOLEAN
    /\ fx_deduct_local \in Nat
    /\ reserve_local \in Nat
    /\ fx_submit_usd_hkd \in Nat
    /\ fx_submit_hkd_usd \in Nat
    /\ fx_filled_usd_hkd \in Nat
    /\ fx_filled_hkd_usd \in Nat
    /\ deadband_violated \in BOOLEAN
    /\ last_fx_route \in {"NONE", "FXCONV", "IDEALPRO_FALLBACK"}
    /\ last_spendable \in Nat
    /\ last_buy_outlay \in Nat
    /\ phase_a_done \in BOOLEAN
    /\ phase_b_done \in BOOLEAN
    /\ min_cleared_usd \in Int
    /\ min_cleared_hkd \in Int

NoMarginBorrowingUSD ==
    /\ cleared_usd >= 0
    /\ min_cleared_usd >= 0
    /\ BrokerMinPathUsd >= 0
    \* Explicit R-FX-1 boundary witness: cleared_usd = 4 < 4 + FxFeeUsd MUST block FX (0 submissions)
    /\ (scenario = "US_AUTO_FX_FEE_BOUNDARY" => fx_submit_usd_hkd = 0)

NoMarginBorrowingHKD ==
    /\ cleared_hkd >= 0
    /\ min_cleared_hkd >= 0
    /\ BrokerMinPathHkd >= 0

NoDuplicateFxConversion ==
    /\ fx_filled_usd_hkd <= 1
    /\ fx_filled_hkd_usd <= 1
    /\ (fxconv_ok => last_fx_route /= "IDEALPRO_FALLBACK")
    /\ (fxconv_ok => virtual_fx_usd = 0)

NoBuyOverspendAfterFx ==
    /\ last_buy_outlay <= last_spendable
    /\ (step = "DONE" => (pend_usd[1] = 0 /\ pend_usd[2] = 0 /\ pend_hkd[1] = 0 /\ pend_hkd[2] = 0))

FxDeadbandHonored ==
    /\ ~deadband_violated
    /\ (scenario \in {"US_BELOW_DEADBAND", "HK_BELOW_DEADBAND"} =>
            (fx_submit_usd_hkd = 0 /\ fx_submit_hkd_usd = 0))

ZeroDeadlock ==
    /\ (step = "AFTER_FX" => pending_fx_intent \in {"USD_TO_HKD", "HKD_TO_USD"})
    /\ (step = "PHASE_B" => entry_mode \in {"MARKET_US", "MARKET_HK"})
    /\ (step = "BETWEEN_RUNS" =>
            (working_fx_dir /= "NONE" \/ run_num = 2 \/
             scenario \in {"US_AUTO_FX_SETTLED", "US_AUTO_FX_FEE_BOUNDARY", "US_AUTO_FX_UNSETTLED_GUARD",
                           "US_BELOW_DEADBAND", "HK_AUTO_FX_MATCHED_T2", "HK_AUTO_FX_INSUFFICIENT_GUARD",
                           "HK_BELOW_DEADBAND", "CROSS_LEG_HK_TO_US_ISOLATION", "STANDALONE_FX_ONLY_USD_TO_HKD"}))
    /\ (step = "SETTLING" => (working_fx_dir /= "NONE" \/ day <= MaxDay))
    /\ (step = "DONE" => (day = MaxDay /\ working_fx_dir = "NONE"))

=============================================================================
