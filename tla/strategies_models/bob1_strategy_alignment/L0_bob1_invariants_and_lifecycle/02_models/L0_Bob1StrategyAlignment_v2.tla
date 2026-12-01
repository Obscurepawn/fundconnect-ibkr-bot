-------------------- MODULE L0_Bob1StrategyAlignment_v2 --------------------
EXTENDS Integers, FiniteSets, TLC

\* ============================ var <-> code map ============================
\* Weight scaling: integer per-mille units (1000 == 1.000, 975 == 0.975, 940 == 0.940, 920 == 0.920,
\*   600 == 0.600, 450 == 0.450, 350 == 0.350, 140 == 0.140, 120 == 0.120, 50 == 0.050, 30 == 0.030, 25 == 0.025).
\*
\* Fixes verified in v2 (retiring Candidate L0-A):
\*   - Fix L0-A1: AllocationState.prior_state shallow O(1) pre-evaluation snapshot
\*                (src/fundconnect_bot/strategies/portfolio_alloc.py:495-565, 1023-1096)
\*   - Fix L0-A2: _resolve_prev_allocation_state unwraps loaded.prior_allocation_state() when
\*                loaded.last_eval_asof == target_asof (src/fundconnect_bot/strategies/composite.py:522-572)
\*   - Fix L0-A3: SleeveDayRecord JSON-precision canonicalization on state_dir load/bootstrap
\*                (src/fundconnect_bot/strategies/composite.py:680-693)
\*
\* CONSTANTS
\*   MaxWeeks          - multi-week / multi-month lifecycle horizon (3 primary: M1W1, M1W2, M2W1; 4 scale: +M2W2)
\*   MaxSameDayReruns  - max repeated same-day re-runs per week (1 primary; 2 scale -> verifies Run 1 -> Run 2 -> Run 3)
\*   HasPrevPlanModes  - BOOLEAN domain modeling CLI intact plans/ (TRUE) vs state_dir-only / pruned plans/ (FALSE)
\*                       (src/fundconnect_bot/cli.py:368-379, 393; src/fundconnect_bot/strategies/composite.py:522-572)
\*   AllocRegimes      - monthly allocator regime set exercising HRP bounds, slack recycling (active vs all-idle),
\*                       Rattray negative-trend damping (mixed vs all-negative SHY overflow), and <3% drift retention
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:400-458, 808-1120)
\*   SleeveBundles     - covering regime bundles across US Macro v4, US SQM v2, HK ETF v2, and HK BlueChip v2
\*
\* VARIABLES
\*   week              - current asof_date week index in 0..MaxWeeks (w<=2 -> Month 1, w>=3 -> Month 2)
\*                       DENOTES: weekly plan asof_date stepping across intra-month and monthly boundaries
\*   phase             - lifecycle phase in {"EVAL_WEEK", "AFTER_EVAL", "DONE"}
\*                       DENOTES: weekly evaluation vs optional same-day re-runs / commit-and-advance
\*   has_prev_plan     - whether strictly older previous_plan (plan_*.json) is supplied to build_weekly_plan
\*                       (src/fundconnect_bot/cli.py:393, 444; src/fundconnect_bot/strategies/composite.py:536, 645)
\*                       DENOTES: TRUE (CLI with prior plan file) vs FALSE (state_dir-only / direct build_weekly_plan)
\*   max_hist_used     - latest history session date read by allocator (must stay <= week for PIT causality)
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:660-662, 863)
\*                       DENOTES: witness for strictly causal <= asof_date data slicing
\*
\*   --- Sleeve 1: US Macro All-Weather v4 (src/fundconnect_bot/strategies/us_macro.py:350-404, 646-973, 1125-1257) ---
\*   mac_step          - staggered 2W tranche step counter (0 = cold start, increments by 1 per weekly eval)
\*                       (src/fundconnect_bot/strategies/us_macro.py:1148, 1153, 1165)
\*   mac_updated_slot  - tranche slot overwritten on last evaluation (0 on cold start, else (step_before) % 2)
\*                       (src/fundconnect_bot/strategies/us_macro.py:1150, 1156-1160)
\*   mac_t0, mac_t1    - K=2 staggered tranche slot weight records [core, tlt, ibit, china, shy]
\*                       (src/fundconnect_bot/strategies/us_macro.py:1144-1166)
\*   mac_fresh         - latest weekly fresh_raw tranche weight record [core, tlt, ibit, china, shy]
\*                       (src/fundconnect_bot/strategies/us_macro.py:744-973, 1187)
\*   mac_w             - blended & quantized sleeve weight record [core, tlt, ibit, china, shy]
\*                       (src/fundconnect_bot/strategies/us_macro.py:1162, 1191, 1220-1232)
\*   mac_sbc_pos       - regime witness: sbc_corr > 0 on last fresh evaluation (src/fundconnect_bot/strategies/us_macro.py:758, 889)
\*   mac_shy_bear      - regime witness: shy_in_rate_shock on last fresh evaluation (src/fundconnect_bot/strategies/us_macro.py:955-962)
\*   mac_ibit_trend    - regime witness: IBIT trend+vol gate passed (src/fundconnect_bot/strategies/us_macro.py:661-671)
\*   mac_ibit_crypto   - regime witness: IBIT 4-factor PIT Cryptoracle gate passed (src/fundconnect_bot/strategies/us_macro.py:674-688)
\*
\*   --- Sleeve 2: US Sector Quality Momentum v2 (src/fundconnect_bot/strategies/us_quality_mom.py:344-365, 810-985) ---
\*   sqm_selected      - subset of universe stock IDs selected (|selected| <= 10, <= 2 per sector)
\*                       (src/fundconnect_bot/strategies/us_quality_mom.py:834-868)
\*   sqm_retained      - subset of previously held stocks retained via hysteresis buffer (rank <= 16 & mom > 0)
\*                       (src/fundconnect_bot/strategies/us_quality_mom.py:820-821, 836-845)
\*   sqm_w             - function [SqmStocks \cup {"SHY"} -> 0..975] sleeve weights
\*                       (src/fundconnect_bot/strategies/us_quality_mom.py:883-981)
\*   sqm_prev_w        - prior week's SQM sleeve weights (for 2.5% drift lock check)
\*                       (src/fundconnect_bot/strategies/us_quality_mom.py:913-959)
\*   sqm_drift_locked  - witness: TRUE iff 2.5% whole-sleeve drift lock retained previous weights (src/fundconnect_bot/strategies/us_quality_mom.py:920-929)
\*   sqm_regime        - last SQM scenario profile evaluated
\*
\*   --- Sleeve 3: HK ETF Southbound Rotation v2 (src/fundconnect_bot/strategies/hk_etf.py:313, 494-690) ---
\*   hk_etf_selected   - selected directional HK ETF subset from {"2800","2828","3033","3081"}
\*                       (src/fundconnect_bot/strategies/hk_etf.py:580-608)
\*   hk_etf_shocked    - shocked ETF subset forced to 0.0 bypassing GP smoothing (src/fundconnect_bot/strategies/hk_etf.py:494, 506-508, 536-539, 652)
\*   hk_etf_w          - function [{"2800","2828","3033","3081","3053"} -> 0..940] sleeve weights (src/fundconnect_bot/strategies/hk_etf.py:610-680)
\*
\*   --- Sleeve 4: HK Southbound BlueChip v2 (src/fundconnect_bot/strategies/hk_bluechip.py:362-423, 584-749) ---
\*   hk_bc_w           - function [BcStocks -> 0..140] sleeve weights (single cap <= 140, gross <= 920)
\*                       (src/fundconnect_bot/strategies/hk_bluechip.py:681-735)
\*   hk_bc_prev_w      - prior week's HK BC sleeve weights (for L1-NTZ & <2.5% micro-trade filter check)
\*   hk_bc_regime      - last HK BC regime evaluated in {"COLD_START","IN_NTZ","MICRO_DELTA","REBALANCE_CAP","EXIT_BELOW_MIN"}
\*
\*   --- Monthly HRP Strategic Allocator & Persistence (src/fundconnect_bot/strategies/portfolio_alloc.py:495-565, 808-1120; src/fundconnect_bot/strategies/composite.py:522-572, 816-861) ---
\*   alloc_w           - live 4-sleeve allocation weights [us_macro, us_sqm, hk_etf, hk_bluechip]
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:1047-1100)
\*   alloc_shy         - live Rattray all-negative overflow weight routed strictly to SHY.US
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:456-457; src/fundconnect_bot/strategies/composite.py:875-882)
\*   alloc_action      - last allocator action in {"NONE","INITIALIZED","REBALANCED","RETAINED_DRIFT_BAND","RETAINED_INTRA_MONTH"}
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:878, 1065, 1096)
\*   alloc_regime      - last monthly boundary allocator regime evaluated
\*   alloc_slack_fired - witness: TRUE iff excess-slack >45% recycling fired on last monthly eval (src/fundconnect_bot/strategies/portfolio_alloc.py:418)
\*   alloc_all_neg     - witness: TRUE iff all 4 sleeves had negative 126d trend on last monthly eval (src/fundconnect_bot/strategies/portfolio_alloc.py:450-457)
\*   alloc_eval_month  - last_eval_month in AllocationState (0 = none, 1 = M1, 2 = M2) (src/fundconnect_bot/strategies/portfolio_alloc.py:501)
\*   alloc_eval_asof   - last_eval_asof week in AllocationState (0 = none, 1..MaxWeeks) (src/fundconnect_bot/strategies/portfolio_alloc.py:502)
\*   prev_plan_alloc   - shallow AllocationState embedded in strictly older previous_plan (src/fundconnect_bot/strategies/composite.py:536-546)
\*   disk_alloc        - persisted AllocationState (with shallow O(1) prior_state!) in state_dir/bob1_allocation_state.json
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:505-531; src/fundconnect_bot/strategies/composite.py:548-572, 816-861)
\*   first_run_alloc_w - live sleeve weights emitted by Run 1 on current week (for same-day re-run idempotency check)
\*   first_run_shy     - shy_overflow emitted by Run 1 on current week
\*   first_run_action  - allocator action emitted by Run 1 on current week
\*   rerun_count       - number of same-day re-runs executed on current week (0..MaxSameDayReruns)
\*   rerun_w_mismatch  - witness: TRUE iff any same-day re-run emitted DIFFERENT allocation weights/shy_overflow than Run 1
\*   rerun_act_mismatch- witness: TRUE iff any same-day re-run emitted DIFFERENT allocator action than Run 1
\*   last_week_inputs  - cached current week's deterministic market inputs so same-day re-runs see identical market data
\*
\* ACTIONS
\*   EvalWeekPlan      - execute build_weekly_plan(asof=week+1) across all 4 sleeves + monthly allocator + disk save
\*                       (src/fundconnect_bot/strategies/composite.py:660-899)
\*   RerunSameDay      - re-execute build_weekly_plan(asof=week) on the SAME day (verifies Fix L0-A1/A2/A3!)
\*                       (src/fundconnect_bot/cli.py:382-454; src/fundconnect_bot/strategies/composite.py:522-572, 816-861)
\*   CommitAndContinue - finalize current week into prev_plan_alloc (if has_prev_plan) and advance to next week or DONE
\*   Terminate         - terminal stutter at phase = "DONE" (enables strict TLC deadlock checking)
\* =========================================================================

CONSTANTS
    MaxWeeks,
    MaxSameDayReruns,
    HasPrevPlanModes,
    AllocRegimes,
    SleeveBundles

VARIABLES
    week,
    phase,
    has_prev_plan,
    max_hist_used,
    mac_step,
    mac_updated_slot,
    mac_t0,
    mac_t1,
    mac_fresh,
    mac_w,
    mac_sbc_pos,
    mac_shy_bear,
    mac_ibit_trend,
    mac_ibit_crypto,
    sqm_selected,
    sqm_retained,
    sqm_w,
    sqm_prev_w,
    sqm_drift_locked,
    sqm_regime,
    hk_etf_selected,
    hk_etf_shocked,
    hk_etf_w,
    hk_bc_w,
    hk_bc_prev_w,
    hk_bc_regime,
    alloc_w,
    alloc_shy,
    alloc_action,
    alloc_regime,
    alloc_slack_fired,
    alloc_all_neg,
    alloc_eval_month,
    alloc_eval_asof,
    prev_plan_alloc,
    disk_alloc,
    first_run_alloc_w,
    first_run_shy,
    first_run_action,
    rerun_count,
    rerun_w_mismatch,
    rerun_act_mismatch,
    last_week_inputs

vars == <<
    week, phase, has_prev_plan, max_hist_used,
    mac_step, mac_updated_slot, mac_t0, mac_t1, mac_fresh, mac_w,
    mac_sbc_pos, mac_shy_bear, mac_ibit_trend, mac_ibit_crypto,
    sqm_selected, sqm_retained, sqm_w, sqm_prev_w, sqm_drift_locked, sqm_regime,
    hk_etf_selected, hk_etf_shocked, hk_etf_w,
    hk_bc_w, hk_bc_prev_w, hk_bc_regime,
    alloc_w, alloc_shy, alloc_action, alloc_regime, alloc_slack_fired, alloc_all_neg,
    alloc_eval_month, alloc_eval_asof, prev_plan_alloc, disk_alloc,
    first_run_alloc_w, first_run_shy, first_run_action,
    rerun_count, rerun_w_mismatch, rerun_act_mismatch, last_week_inputs
>>

Abs(x) == IF x >= 0 THEN x ELSE -x
Min2(a, b) == IF a <= b THEN a ELSE b
Max2(a, b) == IF a >= b THEN a ELSE b
Max0(x) == IF x > 0 THEN x ELSE 0

MonthOf(w) == IF w <= 2 THEN 1 ELSE 2

\* ---- Sleeve 1: US Macro All-Weather v4 helpers (src/fundconnect_bot/strategies/us_macro.py:646-973, 1125-1257) ----
ZeroMac == [core |-> 0, tlt |-> 0, ibit |-> 0, china |-> 0, shy |-> 0]
MacSum(rec) == rec.core + rec.tlt + rec.ibit + rec.china + rec.shy

ComputeMacFresh(sbc_pos, shy_bear, ib_trend, ib_crypto, risk_off) ==
    LET w_china == 0  \* cfg.china_cap = 0.0 (src/fundconnect_bot/strategies/us_macro.py:398, 699-700)
        w_ibit  == IF ib_trend /\ ib_crypto THEN (IF risk_off THEN 50 ELSE 100) ELSE 0  \* (src/fundconnect_bot/strategies/us_macro.py:646-691)
        w_tlt   == IF (~sbc_pos /\ ~risk_off) THEN 100 ELSE 0  \* sbc_corr > 0 => TLT == 0 (src/fundconnect_bot/strategies/us_macro.py:884-906)
        w_core  == IF risk_off THEN 300 ELSE 650
        slack   == Max0(975 - (w_core + w_tlt + w_ibit + w_china))
        w_shy   == IF shy_bear THEN 0 ELSE slack  \* Antonacci SHY rate-hike cash rule (src/fundconnect_bot/strategies/us_macro.py:953-963)
    IN [core |-> w_core, tlt |-> w_tlt, ibit |-> w_ibit, china |-> w_china, shy |-> w_shy]

BlendMac(t0, t1) ==
    [core  |-> (t0.core  + t1.core)  \div 2,
     tlt   |-> (t0.tlt   + t1.tlt)   \div 2,
     ibit  |-> (t0.ibit  + t1.ibit)  \div 2,
     china |-> (t0.china + t1.china) \div 2,
     shy   |-> (t0.shy   + t1.shy)   \div 2]

\* ---- Sleeve 2: US Sector Quality Momentum v2 helpers (src/fundconnect_bot/strategies/us_quality_mom.py:810-985) ----
SqmStocks == {"S1A", "S1B", "S1C", "S2A", "S2B", "S3A", "S3B", "S4A", "S4B", "S5A", "S5B", "S6A"}
SqmSectors == {1, 2, 3, 4, 5, 6}

SqmSectorOf(s) ==
    CASE s \in {"S1A", "S1B", "S1C"} -> 1
      [] s \in {"S2A", "S2B"}        -> 2
      [] s \in {"S3A", "S3B"}        -> 3
      [] s \in {"S4A", "S4B"}        -> 4
      [] s \in {"S5A", "S5B"}        -> 5
      [] OTHER                       -> 6

SqmRank(reg, s) ==
    IF reg = "INIT_SECTOR_CAP" THEN
        CASE s = "S1A" -> 1  [] s = "S1B" -> 2  [] s = "S1C" -> 3  [] s = "S2A" -> 4
          [] s = "S2B" -> 5  [] s = "S3A" -> 6  [] s = "S3B" -> 7  [] s = "S4A" -> 8
          [] s = "S4B" -> 9  [] s = "S5A" -> 10 [] s = "S5B" -> 11 [] OTHER     -> 12
    ELSE IF reg = "HYST_RETAIN_14_DROP_18_NEG" THEN
        CASE s = "S1A" -> 1  [] s = "S1C" -> 2  [] s = "S2B" -> 3  [] s = "S2A" -> 4
          [] s = "S3A" -> 5  [] s = "S3B" -> 6  [] s = "S4A" -> 7  [] s = "S4B" -> 8
          [] s = "S5B" -> 9  [] s = "S6A" -> 10 [] s = "S1B" -> 14 [] OTHER     -> 18
    ELSE
        CASE s = "S1A" -> 1  [] s = "S1B" -> 2  [] s = "S2A" -> 3  [] s = "S2B" -> 4
          [] s = "S3A" -> 5  [] s = "S3B" -> 6  [] s = "S4A" -> 7  [] s = "S4B" -> 8
          [] s = "S5A" -> 9  [] s = "S5B" -> 10 [] s = "S1C" -> 11 [] OTHER     -> 12

SqmMomPos(reg, s) ==
    ~(reg = "HYST_RETAIN_14_DROP_18_NEG" /\ s = "S2A")

SqmComputeSelection(reg, prev_held) ==
    LET retained == {s \in prev_held : SqmMomPos(reg, s) /\ SqmRank(reg, s) <= 16}
        sel ==
            IF reg = "INIT_SECTOR_CAP" THEN
                {"S1A", "S1B", "S2A", "S2B", "S3A", "S3B", "S4A", "S4B", "S5A", "S5B"}
            ELSE IF reg = "HYST_RETAIN_14_DROP_18_NEG" THEN
                IF prev_held = {} THEN
                    {"S1A", "S1C", "S2B", "S3A", "S3B", "S4A", "S4B", "S5B", "S6A", "S1B"}
                ELSE
                    (retained \cup {"S6A"})
            ELSE
                IF prev_held /= {} THEN prev_held
                ELSE {"S1A", "S1B", "S2A", "S2B", "S3A", "S3B", "S4A", "S4B", "S5A", "S5B"}
    IN [selected |-> sel, retained |-> retained \cap sel]

ZeroSqmW == [s \in SqmStocks \cup {"SHY"} |-> 0]

SqmAimWeights(reg, sel) ==
    LET n == Cardinality(sel)
        per_s == IF n = 0 THEN 0 ELSE Min2(120, 900 \div n)
        w_st(s) ==
            IF s \notin sel THEN 0
            ELSE IF reg = "DRIFT_UNDER_25" /\ s = "S1A" THEN Min2(120, per_s + 15)
            ELSE IF reg = "DRIFT_UNDER_25" /\ s = "S1B" THEN Max0(per_s - 15)
            ELSE per_s
        eq_tot == IF n = 0 THEN 0
                  ELSE IF reg = "DRIFT_UNDER_25" /\ "S1A" \in sel /\ "S1B" \in sel
                       THEN (n - 2) * per_s + w_st("S1A") + w_st("S1B")
                       ELSE n * per_s
        shy_w == Max0(975 - eq_tot)
    IN [s \in SqmStocks \cup {"SHY"} |-> IF s = "SHY" THEN shy_w ELSE w_st(s)]

RECURSIVE SumOverSet(_, _)
SumOverSet(f, S) ==
    IF S = {} THEN 0
    ELSE LET x == CHOOSE e \in S : TRUE
         IN f[x] + SumOverSet(f, S \ {x})

\* ---- Sleeve 3: HK ETF Southbound Rotation v2 helpers (src/fundconnect_bot/strategies/hk_etf.py:313, 494-690) ----
HkEtfSyms == {"2800", "2828", "3033", "3081", "3053"}
HkCoreCluster == {"2800", "2828", "3033"}
ZeroHkEtfW == [s \in HkEtfSyms |-> 0]

ComputeHkEtfStep(reg, prev_w, is_cold) ==
    LET shocked ==
            CASE reg = "ACUTE_SHOCK"    -> {"2800", "2828", "3033"}
              [] reg = "OWN_SHOCK_2800" -> {"2800"}
              [] OTHER                  -> {}
        sel ==
            CASE reg = "CLUSTER_COMPETE_GOLD" -> {"2800", "3081"}
              [] reg = "ACUTE_SHOCK"          -> {"3081"}
              [] reg = "OWN_SHOCK_2800"       -> {"2828", "3081"}
              [] OTHER                        -> {"2800", "3081"}
        aim ==
            [s \in HkEtfSyms |->
                IF s = "3053" THEN
                    IF sel = {"3081"} THEN 320 ELSE 100
                ELSE IF s \in sel THEN
                    IF Cardinality(sel) = 1 THEN 600 ELSE 410
                ELSE 0]
        dir_blend(k) ==
            IF is_cold THEN aim[k]
            ELSE IF k \in shocked THEN 0
            ELSE LET b == (450 * prev_w[k] + 550 * aim[k]) \div 1000
                 IN IF b >= 40 THEN b ELSE 0
        d2800 == dir_blend("2800")
        d2828 == dir_blend("2828")
        d3033 == dir_blend("3033")
        d3081 == dir_blend("3081")
        d_sum == d2800 + d2828 + d3033 + d3081
        rem_mmf == Max0(920 - d_sum)
        w3053 == IF is_cold THEN aim["3053"] ELSE (IF rem_mmf >= 60 THEN rem_mmf ELSE 0)
        final_w == [s \in HkEtfSyms |->
            CASE s = "2800" -> d2800
              [] s = "2828" -> d2828
              [] s = "3033" -> d3033
              [] s = "3081" -> d3081
              [] OTHER      -> w3053]
    IN [selected |-> sel, shocked |-> shocked, w |-> final_w]

\* ---- Sleeve 4: HK Southbound BlueChip v2 helpers (src/fundconnect_bot/strategies/hk_bluechip.py:362-423, 584-749) ----
BcStocks == {1, 2, 3, 4, 5, 6, 7}
ZeroBcW == [i \in BcStocks |-> 0]

ComputeHkBcStep(reg, prev_w, is_cold) ==
    LET raw_opt ==
            [i \in BcStocks |->
                IF is_cold \/ reg = "REBALANCE_CAP" THEN
                    IF i <= 6 THEN 140 ELSE 80
                ELSE IF reg = "IN_NTZ" THEN
                    prev_w[i]
                ELSE IF reg = "MICRO_DELTA" THEN
                    IF i = 1 THEN prev_w[1] + 20 ELSE IF i = 2 THEN Max0(prev_w[2] - 20) ELSE prev_w[i]
                ELSE
                    IF i = 7 THEN 0 ELSE prev_w[i]]
        blended(i) ==
            IF is_cold THEN raw_opt[i]
            ELSE (prev_w[i] + raw_opt[i]) \div 2
        filtered(i) ==
            LET w_cur == prev_w[i]
                w_new == blended(i)
                w1 == IF w_new < 25
                      THEN (IF w_cur >= 25 /\ w_new >= 13 THEN w_cur ELSE 0)
                      ELSE IF w_cur > 0 /\ Abs(w_new - w_cur) < 25
                           THEN w_cur
                           ELSE w_new
            IN IF w1 >= 25 THEN Min2(140, w1) ELSE 0
        w_map == [i \in BcStocks |->
                    IF reg = "EXIT_BELOW_MIN" /\ ~is_cold /\ i = 7 /\ prev_w[7] <= 80
                    THEN 0
                    ELSE filtered(i)]
    IN w_map

\* ---- Monthly HRP Strategic Allocator with Fix L0-A1/A2 shallow prior_state ----
\* (src/fundconnect_bot/strategies/portfolio_alloc.py:495-565, 808-1120; src/fundconnect_bot/strategies/composite.py:522-572, 816-861)
SleeveNames == {"us_macro", "us_sqm", "hk_etf", "hk_bluechip"}
ZeroAllocW == [k \in SleeveNames |-> 0]
NullShallow == [valid |-> FALSE, w |-> ZeroAllocW, shy |-> 0, eval_month |-> 0, eval_asof |-> 0]
NullDiskAlloc == [valid |-> FALSE, w |-> ZeroAllocW, shy |-> 0, eval_month |-> 0, eval_asof |-> 0, prior |-> NullShallow]

ToShallow(st) ==
    [valid |-> st.valid, w |-> st.w, shy |-> st.shy, eval_month |-> st.eval_month, eval_asof |-> st.eval_asof]

HrpBaseW == [us_macro |-> 300, us_sqm |-> 250, hk_etf |-> 200, hk_bluechip |-> 250]

ComputeMonthlyProposed(areg) ==
    CASE areg = "NORMAL_BOUNDS" ->
            [w |-> [us_macro |-> 350, us_sqm |-> 250, hk_etf |-> 200, hk_bluechip |-> 200],
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]
      [] areg = "SLACK_WITH_ACTIVE" ->
            [w |-> [us_macro |-> 270, us_sqm |-> 260, hk_etf |-> 210, hk_bluechip |-> 260],
             shy |-> 0, slack_fired |-> TRUE, all_neg |-> FALSE]
      [] areg = "SLACK_ALL_IDLE" ->
            [w |-> HrpBaseW,
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]
      [] areg = "RATTRAY_MIXED" ->
            [w |-> [us_macro |-> 360, us_sqm |-> 340, hk_etf |-> 150, hk_bluechip |-> 150],
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]
      [] areg = "RATTRAY_ALL_NEG" ->
            [w |-> [us_macro |-> 195, us_sqm |-> 163, hk_etf |-> 130, hk_bluechip |-> 162],
             shy |-> 350, slack_fired |-> FALSE, all_neg |-> TRUE]
      [] OTHER ->
            [w |-> [us_macro |-> 320, us_sqm |-> 230, hk_etf |-> 200, hk_bluechip |-> 250],
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]

MaxAllocDrift(w1, shy1, w2, shy2) ==
    Max2(
        Max2(Abs(w1.us_macro - w2.us_macro), Abs(w1.us_sqm - w2.us_sqm)),
        Max2(Max2(Abs(w1.hk_etf - w2.hk_etf), Abs(w1.hk_bluechip - w2.hk_bluechip)),
             Abs(shy1 - shy2))
    )

\* Verbatim fixed _resolve_prev_allocation_state (src/fundconnect_bot/strategies/composite.py:522-572)
\* - If previous_plan.asof_date < target_asof: return previous_plan's AllocationState (:536-546)
\* - Else from state_dir/bob1_allocation_state.json (:548-572):
\*   - If loaded_asof < target_asof: return loaded (:555-556)
\*   - If loaded_asof == target_asof: unwrap loaded.prior_allocation_state() if prior_asof < target_asof (:557-571)
ResolvePrevAllocStateV2(target_w, use_prev_plan, p_alloc, d_alloc) ==
    IF use_prev_plan /\ p_alloc.valid /\ p_alloc.eval_asof < target_w
    THEN p_alloc
    ELSE IF d_alloc.valid /\ d_alloc.eval_asof < target_w
    THEN ToShallow(d_alloc)
    ELSE IF d_alloc.valid /\ d_alloc.eval_asof = target_w
    THEN IF d_alloc.prior.valid /\ d_alloc.prior.eval_asof < target_w
         THEN d_alloc.prior
         ELSE NullShallow
    ELSE NullShallow

\* Verbatim fixed compute_bob1_monthly_allocation (src/fundconnect_bot/strategies/portfolio_alloc.py:808-1120)
\* Persists shallow O(1) prior_state = ToShallow(prev_st) whenever prev_st.eval_asof /= target_w (:1023-1034)
RunMonthlyAllocatorV2(target_w, prev_st, prev_disk_prior, areg) ==
    LET ym == MonthOf(target_w)
        is_boundary == (~prev_st.valid \/ prev_st.eval_month /= ym)
        next_prior ==
            IF ~prev_st.valid THEN NullShallow
            ELSE IF prev_st.eval_asof /= target_w THEN ToShallow(prev_st)
            ELSE prev_disk_prior
    IN IF ~is_boundary /\ prev_st.valid THEN
           [w |-> prev_st.w, shy |-> prev_st.shy, action |-> "RETAINED_INTRA_MONTH",
            slack_fired |-> FALSE, all_neg |-> FALSE,
            updated |-> [valid |-> TRUE, w |-> prev_st.w, shy |-> prev_st.shy,
                         eval_month |-> prev_st.eval_month, eval_asof |-> prev_st.eval_asof,
                         prior |-> prev_disk_prior]]
       ELSE
           LET prop ==
                   IF areg = "DRIFT_UNDER_3PCT" /\ prev_st.valid THEN
                       LET d_w == IF prev_st.w.us_macro >= 70
                                  THEN [prev_st.w EXCEPT !.us_macro = @ - 20, !.us_sqm = @ + 20]
                                  ELSE [prev_st.w EXCEPT !.us_macro = @ + 20, !.us_sqm = @ - 20]
                       IN [w |-> d_w, shy |-> prev_st.shy, slack_fired |-> FALSE, all_neg |-> (prev_st.shy > 0)]
                   ELSE ComputeMonthlyProposed(areg)
               drift == IF prev_st.valid THEN MaxAllocDrift(prop.w, prop.shy, prev_st.w, prev_st.shy) ELSE 1000
               drift_ok == (drift >= 30)  \* 3% drift band (src/fundconnect_bot/strategies/portfolio_alloc.py:1021)
           IN IF prev_st.valid /\ ~drift_ok THEN
                  [w |-> prev_st.w, shy |-> prev_st.shy, action |-> "RETAINED_DRIFT_BAND",
                   slack_fired |-> prop.slack_fired, all_neg |-> prop.all_neg,
                   updated |-> [valid |-> TRUE, w |-> prev_st.w, shy |-> prev_st.shy,
                                eval_month |-> ym, eval_asof |-> target_w,
                                prior |-> next_prior]]
              ELSE
                  [w |-> prop.w, shy |-> prop.shy,
                   action |-> IF ~prev_st.valid THEN "INITIALIZED" ELSE "REBALANCED",
                   slack_fired |-> prop.slack_fired, all_neg |-> prop.all_neg,
                   updated |-> [valid |-> TRUE, w |-> prop.w, shy |-> prop.shy,
                                eval_month |-> ym, eval_asof |-> target_w,
                                prior |-> next_prior]]

\* ---- Initial state ----
Init ==
    /\ week = 0
    /\ phase = "EVAL_WEEK"
    /\ has_prev_plan \in HasPrevPlanModes
    /\ max_hist_used = 0
    /\ mac_step = 0
    /\ mac_updated_slot = 0
    /\ mac_t0 = ZeroMac
    /\ mac_t1 = ZeroMac
    /\ mac_fresh = ZeroMac
    /\ mac_w = ZeroMac
    /\ mac_sbc_pos = FALSE
    /\ mac_shy_bear = FALSE
    /\ mac_ibit_trend = FALSE
    /\ mac_ibit_crypto = FALSE
    /\ sqm_selected = {}
    /\ sqm_retained = {}
    /\ sqm_w = ZeroSqmW
    /\ sqm_prev_w = ZeroSqmW
    /\ sqm_drift_locked = FALSE
    /\ sqm_regime = "NONE"
    /\ hk_etf_selected = {}
    /\ hk_etf_shocked = {}
    /\ hk_etf_w = ZeroHkEtfW
    /\ hk_bc_w = ZeroBcW
    /\ hk_bc_prev_w = ZeroBcW
    /\ hk_bc_regime = "COLD_START"
    /\ alloc_w = ZeroAllocW
    /\ alloc_shy = 0
    /\ alloc_action = "NONE"
    /\ alloc_regime = "NONE"
    /\ alloc_slack_fired = FALSE
    /\ alloc_all_neg = FALSE
    /\ alloc_eval_month = 0
    /\ alloc_eval_asof = 0
    /\ prev_plan_alloc = NullShallow
    /\ disk_alloc = NullDiskAlloc
    /\ first_run_alloc_w = ZeroAllocW
    /\ first_run_shy = 0
    /\ first_run_action = "NONE"
    /\ rerun_count = 0
    /\ rerun_w_mismatch = FALSE
    /\ rerun_act_mismatch = FALSE
    /\ last_week_inputs = [areg |-> "NORMAL_BOUNDS"]

\* ---- Transitions ----

EvalWeekPlan ==
    /\ phase = "EVAL_WEEK"
    /\ week < MaxWeeks
    /\ LET next_w == week + 1
           is_cold == (next_w = 1)
       IN \E areg \in (IF next_w = 1 THEN {"NORMAL_BOUNDS", "SLACK_WITH_ACTIVE", "SLACK_ALL_IDLE", "RATTRAY_MIXED", "RATTRAY_ALL_NEG"}
                       ELSE IF MonthOf(next_w) /= MonthOf(week) THEN AllocRegimes
                       ELSE {"NORMAL_BOUNDS"}),
             bundle \in (IF next_w = 1 THEN {"INIT_BULL", "INIT_SBC_BEAR"} ELSE SleeveBundles) :
          LET mac_prof ==
                  CASE bundle = "INIT_BULL"             -> "BULL_IBIT"
                    [] bundle = "INIT_SBC_BEAR"         -> "SBC_POS_SHY_BEAR"
                    [] bundle = "B1_BULL_REBAL"         -> "BULL_IBIT"
                    [] bundle = "B2_SBC_SHOCK_NTZ"      -> "SBC_POS_SHY_BEAR"
                    [] bundle = "B3_TLT_OWNSHOCK_MICRO" -> "NEG_SBC_TLT"
                    [] bundle = "B4_RISKOFF_EXIT"       -> "RISK_OFF_CRYPTO_GATE"
                    [] bundle = "B5_BULL_SHOCK_MICRO"   -> "BULL_IBIT"
                    [] OTHER                            -> "NEG_SBC_TLT"
              sqm_reg ==
                  CASE bundle \in {"INIT_BULL", "INIT_SBC_BEAR"}                                   -> "INIT_SECTOR_CAP"
                    [] bundle \in {"B1_BULL_REBAL", "B3_TLT_OWNSHOCK_MICRO", "B5_BULL_SHOCK_MICRO"} -> "HYST_RETAIN_14_DROP_18_NEG"
                    [] OTHER                                                                        -> "DRIFT_UNDER_25"
              etf_reg ==
                  CASE bundle \in {"INIT_BULL", "INIT_SBC_BEAR", "B1_BULL_REBAL"}                  -> "CLUSTER_COMPETE_GOLD"
                    [] bundle \in {"B2_SBC_SHOCK_NTZ", "B4_RISKOFF_EXIT", "B5_BULL_SHOCK_MICRO"}    -> "ACUTE_SHOCK"
                    [] OTHER                                                                        -> "OWN_SHOCK_2800"
              bc_reg ==
                  CASE bundle \in {"INIT_BULL", "INIT_SBC_BEAR", "B1_BULL_REBAL"}                  -> "REBALANCE_CAP"
                    [] bundle \in {"B2_SBC_SHOCK_NTZ", "B6_TLT_OWNSHOCK_NTZ"}                       -> "IN_NTZ"
                    [] bundle \in {"B3_TLT_OWNSHOCK_MICRO", "B5_BULL_SHOCK_MICRO"}                  -> "MICRO_DELTA"
                    [] OTHER                                                                        -> "EXIT_BELOW_MIN"

              \* 1. Monthly HRP Strategic Allocator (Fix L0-A1/A2/A3; strictly PIT <= next_w)
              p_st     == ResolvePrevAllocStateV2(next_w, has_prev_plan, prev_plan_alloc, disk_alloc)
              a_res    == RunMonthlyAllocatorV2(next_w, p_st, disk_alloc.prior, areg)
              \* Verbatim src/fundconnect_bot/strategies/composite.py:850-861 persistence guard
              new_disk == IF (~disk_alloc.valid \/ disk_alloc.eval_asof <= next_w)
                          THEN a_res.updated
                          ELSE disk_alloc

              \* 2. US Macro All-Weather v4 (staggered 2W K=2)
              sbc_p  == (mac_prof = "SBC_POS_SHY_BEAR")
              shy_b  == (mac_prof = "SBC_POS_SHY_BEAR")
              ib_tr  == (mac_prof \in {"BULL_IBIT", "RISK_OFF_CRYPTO_GATE"})
              ib_cr  == (mac_prof = "BULL_IBIT")
              r_off  == (mac_prof = "RISK_OFF_CRYPTO_GATE")
              m_fr   == ComputeMacFresh(sbc_p, shy_b, ib_tr, ib_cr, r_off)
              m_slot == IF mac_step = 0 THEN 0 ELSE (mac_step % 2)
              new_t0 == IF mac_step = 0 \/ m_slot = 0 THEN m_fr ELSE mac_t0
              new_t1 == IF mac_step = 0 \/ m_slot = 1 THEN m_fr ELSE mac_t1
              new_mw == BlendMac(new_t0, new_t1)

              \* 3. US SQM v2 (hysteresis + sector cap + 2.5% drift lock)
              s_sel  == SqmComputeSelection(sqm_reg, sqm_selected)
              s_aim  == SqmAimWeights(sqm_reg, s_sel.selected)
              s_same == (~is_cold /\ s_sel.selected = sqm_selected)
              s_maxd == IF ~s_same THEN 1000
                        ELSE IF sqm_reg = "DRIFT_UNDER_25" THEN 15 ELSE 100
              s_lock == (s_same /\ s_maxd <= 25)
              new_sw == IF s_lock THEN sqm_w ELSE s_aim

              \* 4. HK ETF v2 (orthogonal cluster dedup + instant shock exit bypassing GP)
              e_res  == ComputeHkEtfStep(etf_reg, hk_etf_w, is_cold)

              \* 5. HK BlueChip v2 (Boyd L1-NTZ + <2.5% micro-trade filter + <=14% cap)
              new_bw == ComputeHkBcStep(bc_reg, hk_bc_w, is_cold)
          IN /\ week'              = next_w
             /\ phase'             = "AFTER_EVAL"
             /\ max_hist_used'     = next_w
             /\ mac_step'          = mac_step + 1
             /\ mac_updated_slot'  = m_slot
             /\ mac_t0'            = new_t0
             /\ mac_t1'            = new_t1
             /\ mac_fresh'         = m_fr
             /\ mac_w'             = new_mw
             /\ mac_sbc_pos'       = sbc_p
             /\ mac_shy_bear'      = shy_b
             /\ mac_ibit_trend'    = ib_tr
             /\ mac_ibit_crypto'   = ib_cr
             /\ sqm_selected'      = s_sel.selected
             /\ sqm_retained'      = s_sel.retained
             /\ sqm_prev_w'        = sqm_w
             /\ sqm_w'             = new_sw
             /\ sqm_drift_locked'  = s_lock
             /\ sqm_regime'        = sqm_reg
             /\ hk_etf_selected'   = e_res.selected
             /\ hk_etf_shocked'    = e_res.shocked
             /\ hk_etf_w'          = e_res.w
             /\ hk_bc_prev_w'      = hk_bc_w
             /\ hk_bc_w'           = new_bw
             /\ hk_bc_regime'      = IF is_cold THEN "COLD_START" ELSE bc_reg
             /\ alloc_w'           = a_res.w
             /\ alloc_shy'         = a_res.shy
             /\ alloc_action'      = a_res.action
             /\ alloc_regime'      = areg
             /\ alloc_slack_fired' = a_res.slack_fired
             /\ alloc_all_neg'     = a_res.all_neg
             /\ alloc_eval_month'  = a_res.updated.eval_month
             /\ alloc_eval_asof'   = a_res.updated.eval_asof
             /\ disk_alloc'        = new_disk
             /\ first_run_alloc_w' = a_res.w
             /\ first_run_shy'     = a_res.shy
             /\ first_run_action'  = a_res.action
             /\ rerun_count'       = 0
             /\ last_week_inputs'  = [areg |-> areg]
             /\ UNCHANGED <<has_prev_plan, prev_plan_alloc, rerun_w_mismatch, rerun_act_mismatch>>

RerunSameDay ==
    \* Repeated same-day re-run(s) of build_weekly_plan(asof=week, state_dir=state_dir, previous_plan=...)
    \* Verifies Fix L0-A1/A2/A3 preserves weights, shy_overflow, action, AND shallow prior_state across 1..MaxSameDayReruns retries!
    /\ phase = "AFTER_EVAL"
    /\ rerun_count < MaxSameDayReruns
    /\ LET p_st     == ResolvePrevAllocStateV2(week, has_prev_plan, prev_plan_alloc, disk_alloc)
           a_res    == RunMonthlyAllocatorV2(week, p_st, disk_alloc.prior, last_week_inputs.areg)
           new_disk == IF (~disk_alloc.valid \/ disk_alloc.eval_asof <= week)
                       THEN a_res.updated
                       ELSE disk_alloc
           w_diff   == (a_res.w /= first_run_alloc_w \/ a_res.shy /= first_run_shy)
           act_diff == (a_res.action /= first_run_action)
       IN /\ alloc_w'            = a_res.w
          /\ alloc_shy'          = a_res.shy
          /\ alloc_action'       = a_res.action
          /\ alloc_slack_fired'  = a_res.slack_fired
          /\ alloc_all_neg'      = a_res.all_neg
          /\ alloc_eval_month'   = a_res.updated.eval_month
          /\ alloc_eval_asof'    = a_res.updated.eval_asof
          /\ disk_alloc'         = new_disk
          /\ rerun_count'        = rerun_count + 1
          /\ rerun_w_mismatch'   = (rerun_w_mismatch \/ w_diff)
          /\ rerun_act_mismatch' = (rerun_act_mismatch \/ act_diff)
          /\ UNCHANGED <<week, phase, has_prev_plan, max_hist_used,
                         mac_step, mac_updated_slot, mac_t0, mac_t1, mac_fresh, mac_w,
                         mac_sbc_pos, mac_shy_bear, mac_ibit_trend, mac_ibit_crypto,
                         sqm_selected, sqm_retained, sqm_w, sqm_prev_w, sqm_drift_locked, sqm_regime,
                         hk_etf_selected, hk_etf_shocked, hk_etf_w,
                         hk_bc_w, hk_bc_prev_w, hk_bc_regime,
                         alloc_regime, prev_plan_alloc,
                         first_run_alloc_w, first_run_shy, first_run_action, last_week_inputs>>

CommitAndContinue ==
    /\ phase = "AFTER_EVAL"
    /\ prev_plan_alloc' = IF has_prev_plan
                          THEN [valid |-> TRUE, w |-> alloc_w, shy |-> alloc_shy,
                                eval_month |-> alloc_eval_month, eval_asof |-> alloc_eval_asof]
                          ELSE prev_plan_alloc
    /\ phase'           = IF week < MaxWeeks THEN "EVAL_WEEK" ELSE "DONE"
    /\ UNCHANGED <<week, has_prev_plan, max_hist_used,
                   mac_step, mac_updated_slot, mac_t0, mac_t1, mac_fresh, mac_w,
                   mac_sbc_pos, mac_shy_bear, mac_ibit_trend, mac_ibit_crypto,
                   sqm_selected, sqm_retained, sqm_w, sqm_prev_w, sqm_drift_locked, sqm_regime,
                   hk_etf_selected, hk_etf_shocked, hk_etf_w,
                   hk_bc_w, hk_bc_prev_w, hk_bc_regime,
                   alloc_w, alloc_shy, alloc_action, alloc_regime, alloc_slack_fired, alloc_all_neg,
                   alloc_eval_month, alloc_eval_asof, disk_alloc,
                   first_run_alloc_w, first_run_shy, first_run_action,
                   rerun_count, rerun_w_mismatch, rerun_act_mismatch, last_week_inputs>>

Terminate ==
    /\ phase = "DONE"
    /\ UNCHANGED vars

Next ==
    \/ EvalWeekPlan
    \/ RerunSameDay
    \/ CommitAndContinue
    \/ Terminate

Spec == Init /\ [][Next]_vars

\* ---- Invariants (BoB #1 Strategy Specification Contracts) ----

MacRecType(r) ==
    /\ r.core \in 0..975 /\ r.tlt \in 0..975 /\ r.ibit \in 0..120
    /\ r.china \in 0..975 /\ r.shy \in 0..975

AllocWType(aw) ==
    /\ aw.us_macro \in 0..1000 /\ aw.us_sqm \in 0..1000
    /\ aw.hk_etf \in 0..1000 /\ aw.hk_bluechip \in 0..1000

TypeOK ==
    /\ week \in 0..MaxWeeks
    /\ phase \in {"EVAL_WEEK", "AFTER_EVAL", "DONE"}
    /\ has_prev_plan \in HasPrevPlanModes
    /\ max_hist_used \in 0..MaxWeeks
    /\ mac_step \in 0..MaxWeeks
    /\ mac_updated_slot \in {0, 1}
    /\ MacRecType(mac_t0) /\ MacRecType(mac_t1) /\ MacRecType(mac_fresh) /\ MacRecType(mac_w)
    /\ mac_sbc_pos \in BOOLEAN /\ mac_shy_bear \in BOOLEAN
    /\ mac_ibit_trend \in BOOLEAN /\ mac_ibit_crypto \in BOOLEAN
    /\ sqm_selected \subseteq SqmStocks /\ sqm_retained \subseteq SqmStocks
    /\ sqm_w \in [SqmStocks \cup {"SHY"} -> 0..975]
    /\ sqm_prev_w \in [SqmStocks \cup {"SHY"} -> 0..975]
    /\ sqm_drift_locked \in BOOLEAN
    /\ hk_etf_selected \subseteq HkEtfSyms /\ hk_etf_shocked \subseteq HkEtfSyms
    /\ hk_etf_w \in [HkEtfSyms -> 0..940]
    /\ hk_bc_w \in [BcStocks -> 0..140] /\ hk_bc_prev_w \in [BcStocks -> 0..140]
    /\ AllocWType(alloc_w) /\ alloc_shy \in 0..1000
    /\ alloc_action \in {"NONE", "INITIALIZED", "REBALANCED", "RETAINED_DRIFT_BAND", "RETAINED_INTRA_MONTH"}
    /\ alloc_slack_fired \in BOOLEAN /\ alloc_all_neg \in BOOLEAN
    /\ alloc_eval_month \in 0..2 /\ alloc_eval_asof \in 0..MaxWeeks
    /\ rerun_count \in 0..MaxSameDayReruns
    /\ rerun_w_mismatch \in BOOLEAN /\ rerun_act_mismatch \in BOOLEAN

ZeroLeverageAndNonNegative ==
    LET mac_tot   == MacSum(mac_w)
        sqm_tot   == SumOverSet(sqm_w, SqmStocks \cup {"SHY"})
        etf_tot   == SumOverSet(hk_etf_w, HkEtfSyms)
        bc_tot    == SumOverSet(hk_bc_w, BcStocks)
        alloc_sum == alloc_w.us_macro + alloc_w.us_sqm + alloc_w.hk_etf + alloc_w.hk_bluechip + alloc_shy
        port_tot  == (alloc_w.us_macro * mac_tot + alloc_w.us_sqm * sqm_tot
                      + alloc_w.hk_etf * etf_tot + alloc_w.hk_bluechip * bc_tot) \div 1000 + alloc_shy
    IN /\ mac_tot <= 975 /\ sqm_tot <= 975 /\ etf_tot <= 940 /\ bc_tot <= 920
       /\ (week > 0 => alloc_sum = 1000)
       /\ port_tot <= 1000
       /\ alloc_shy >= 0

UsAwV4Stag2WContract ==
    week > 0 =>
        /\ mac_updated_slot = ((mac_step - 1) % 2)
        /\ mac_w = BlendMac(mac_t0, mac_t1)
        /\ MacSum(mac_w) <= 975
        /\ mac_fresh.china = 0 /\ mac_w.china = 0
        /\ (mac_sbc_pos => mac_fresh.tlt = 0)
        /\ (mac_shy_bear => mac_fresh.shy = 0)
        /\ ((~mac_ibit_trend \/ ~mac_ibit_crypto) => mac_fresh.ibit = 0)

UsSqmV2HysteresisContract ==
    week > 0 =>
        /\ Cardinality(sqm_selected) <= 10
        /\ \A sec \in SqmSectors : Cardinality({s \in sqm_selected : SqmSectorOf(s) = sec}) <= 2
        /\ \A s \in sqm_retained : SqmRank(sqm_regime, s) <= 16 /\ SqmMomPos(sqm_regime, s)
        /\ \A s \in sqm_selected : SqmMomPos(sqm_regime, s) /\ sqm_w[s] <= 120
        /\ (sqm_drift_locked => sqm_w = sqm_prev_w)
        /\ SumOverSet(sqm_w, SqmStocks \cup {"SHY"}) <= 975

HkEtfV2OrthogonalShockContract ==
    week > 0 =>
        /\ Cardinality(HkCoreCluster \cap hk_etf_selected) <= 1
        /\ \A k \in hk_etf_shocked : hk_etf_w[k] = 0
        /\ SumOverSet(hk_etf_w, HkEtfSyms) <= 940

HkBcV2L1NtzContract ==
    week > 0 =>
        /\ \A i \in BcStocks : hk_bc_w[i] <= 140 /\ (hk_bc_w[i] = 0 \/ hk_bc_w[i] >= 25)
        /\ SumOverSet(hk_bc_w, BcStocks) <= 920
        /\ (hk_bc_regime = "IN_NTZ" => hk_bc_w = hk_bc_prev_w)
        /\ (hk_bc_regime = "MICRO_DELTA" => hk_bc_w = hk_bc_prev_w)

HrpStrategicAllocatorContract ==
    week > 0 =>
        /\ max_hist_used <= week
        /\ (~alloc_all_neg /\ alloc_shy = 0 =>
                \A k \in SleeveNames : alloc_w[k] >= 50 /\ alloc_w[k] <= 600)
        /\ (alloc_all_neg =>
                (\A k \in SleeveNames : alloc_w[k] >= 32 /\ alloc_w[k] <= 600) /\ alloc_shy > 0)
        /\ (alloc_regime = "SLACK_ALL_IDLE" /\ alloc_action \in {"INITIALIZED", "REBALANCED"} =>
                ~alloc_slack_fired)
        /\ (alloc_regime = "RATTRAY_ALL_NEG" /\ alloc_action \in {"INITIALIZED", "REBALANCED"} =>
                alloc_shy > 0)
        /\ (alloc_regime \in {"NORMAL_BOUNDS", "SLACK_WITH_ACTIVE", "SLACK_ALL_IDLE", "RATTRAY_MIXED"}
            /\ alloc_action \in {"INITIALIZED", "REBALANCED"} => alloc_shy = 0)
        /\ (disk_alloc.valid /\ disk_alloc.prior.valid => disk_alloc.prior.eval_asof < disk_alloc.eval_asof)
        /\ ~rerun_w_mismatch
        /\ ~rerun_act_mismatch

=============================================================================
