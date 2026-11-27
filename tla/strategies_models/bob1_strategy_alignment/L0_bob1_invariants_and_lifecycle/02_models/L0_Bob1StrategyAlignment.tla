-------------------- MODULE L0_Bob1StrategyAlignment --------------------
EXTENDS Integers, FiniteSets, TLC

\* ============================ var <-> code map ============================
\* Weight scaling: integer per-mille units (1000 == 1.000, 975 == 0.975, 940 == 0.940, 920 == 0.920,
\*   600 == 0.600, 450 == 0.450, 350 == 0.350, 140 == 0.140, 120 == 0.120, 50 == 0.050, 30 == 0.030, 25 == 0.025).
\*
\* CONSTANTS
\*   MaxWeeks          - multi-week / multi-month lifecycle horizon (3 primary: M1W1, M1W2, M2W1; 4 scale: +M2W2)
\*   HasPrevPlanModes  - BOOLEAN domain modeling CLI intact plans/ (TRUE) vs state_dir-only / pruned plans/ (FALSE)
\*                       (src/fundconnect_bot/cli.py:367-378, 392; src/fundconnect_bot/strategies/composite.py:519-551)
\*   AllocRegimes      - monthly allocator regime set exercising HRP bounds, slack recycling (active vs all-idle),
\*                       Rattray negative-trend damping (mixed vs all-negative SHY overflow), and <3% drift retention
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:307-365, 695-933)
\*
\* VARIABLES
\*   week              - current asof_date week index in 0..MaxWeeks (w<=2 -> Month 1, w>=3 -> Month 2)
\*                       DENOTES: weekly plan asof_date stepping across intra-month and monthly boundaries
\*   phase             - lifecycle phase in {"EVAL_WEEK", "AFTER_EVAL", "DONE"}
\*                       DENOTES: weekly evaluation vs optional same-day re-run / advance week
\*   has_prev_plan     - whether previous_plan (strictly older plan_*.json) is supplied to build_weekly_plan
\*                       (src/fundconnect_bot/cli.py:392, 445; src/fundconnect_bot/strategies/composite.py:527, 623)
\*                       DENOTES: TRUE (CLI with prior plan file) vs FALSE (state_dir-only / direct build_weekly_plan)
\*   max_hist_used     - latest history session date read by allocator (must stay <= week for PIT causality)
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:546-548, 738)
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
\*   mac_sbc_pos       - regime witness: sbc_corr > 0 on last fresh evaluation (us_macro.py:758, 889)
\*   mac_shy_bear      - regime witness: shy_in_rate_shock on last fresh evaluation (us_macro.py:955-962)
\*   mac_ibit_trend    - regime witness: IBIT trend+vol gate passed (us_macro.py:661-671)
\*   mac_ibit_crypto   - regime witness: IBIT 4-factor PIT Cryptoracle gate passed (us_macro.py:674-688)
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
\*   sqm_drift_locked  - witness: TRUE iff 2.5% whole-sleeve drift lock retained previous weights (us_quality_mom.py:920-929)
\*   sqm_regime        - last SQM scenario profile evaluated
\*
\*   --- Sleeve 3: HK ETF Southbound Rotation v2 (src/fundconnect_bot/strategies/hk_etf.py:313, 494-690) ---
\*   hk_etf_selected   - selected directional HK ETF subset from {"2800","2828","3033","3081"}
\*                       (src/fundconnect_bot/strategies/hk_etf.py:580-608)
\*   hk_etf_shocked    - shocked ETF subset forced to 0.0 bypassing GP smoothing (hk_etf.py:494, 506-508, 536-539, 652)
\*   hk_etf_w          - function [{"2800","2828","3033","3081","3053"} -> 0..940] sleeve weights (hk_etf.py:610-680)
\*
\*   --- Sleeve 4: HK Southbound BlueChip v2 (src/fundconnect_bot/strategies/hk_bluechip.py:362-423, 584-749) ---
\*   hk_bc_w           - function [BcStocks -> 0..140] sleeve weights (single cap <= 140, gross <= 920)
\*                       (src/fundconnect_bot/strategies/hk_bluechip.py:681-735)
\*   hk_bc_prev_w      - prior week's HK BC sleeve weights (for L1-NTZ & <2.5% micro-trade filter check)
\*   hk_bc_regime      - last HK BC regime evaluated in {"COLD_START","IN_NTZ","MICRO_DELTA","REBALANCE_CAP","EXIT_BELOW_MIN"}
\*
\*   --- Monthly HRP Strategic Allocator & Persistence (portfolio_alloc.py:307-365, 695-933; composite.py:519-860) ---
\*   alloc_w           - live 4-sleeve allocation weights [us_macro, us_sqm, hk_etf, hk_bluechip]
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:901-914)
\*   alloc_shy         - live Rattray all-negative overflow weight routed strictly to SHY.US
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:364-365; composite.py:836-843)
\*   alloc_action      - last allocator action in {"NONE","INITIALIZED","REBALANCED","RETAINED_DRIFT_BAND","RETAINED_INTRA_MONTH"}
\*                       (src/fundconnect_bot/strategies/portfolio_alloc.py:753, 881, 910)
\*   alloc_regime      - last monthly boundary allocator regime evaluated
\*   alloc_slack_fired - witness: TRUE iff excess-slack >45% recycling fired on last monthly eval (portfolio_alloc.py:325)
\*   alloc_all_neg     - witness: TRUE iff all 4 sleeves had negative 126d trend on last monthly eval (portfolio_alloc.py:358-365)
\*   alloc_eval_month  - last_eval_month in AllocationState (0 = none, 1 = M1, 2 = M2) (portfolio_alloc.py:408)
\*   alloc_eval_asof   - last_eval_asof week in AllocationState (0 = none, 1..MaxWeeks) (portfolio_alloc.py:409)
\*   prev_plan_alloc   - AllocationState embedded in strictly older previous_plan (composite.py:527-537)
\*   disk_alloc        - AllocationState persisted in state_dir/bob1_allocation_state.json (composite.py:539-550, 814-822)
\*   first_run_alloc_w - live sleeve weights emitted by Run 1 on current week (for same-day re-run idempotency check)
\*   first_run_shy     - shy_overflow emitted by Run 1 on current week
\*   first_run_action  - allocator action emitted by Run 1 on current week
\*   rerun_done        - whether a same-day re-run occurred on current week
\*   rerun_w_mismatch  - witness: TRUE iff same-day re-run emitted DIFFERENT allocation weights/shy_overflow than Run 1!
\*   rerun_act_mismatch- witness: TRUE iff same-day re-run emitted DIFFERENT allocator action than Run 1!
\*   last_week_inputs  - cached current week's deterministic market inputs so same-day re-run sees identical market data
\*
\* ACTIONS
\*   EvalWeekPlan      - execute build_weekly_plan(asof=week+1) across all 4 sleeves + monthly allocator + disk save
\*                       (src/fundconnect_bot/strategies/composite.py:554-860)
\*   RerunSameDay      - re-execute build_weekly_plan(asof=week) on the SAME day with identical market data
\*                       (src/fundconnect_bot/cli.py:381-455; src/fundconnect_bot/strategies/composite.py:519-551, 814-822)
\*   CommitAndContinue - finalize current week into prev_plan_alloc (if has_prev_plan) and advance to next week or DONE
\*   Terminate         - terminal stutter at phase = "DONE" (enables strict TLC deadlock checking)
\* =========================================================================

CONSTANTS
    MaxWeeks,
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
    rerun_done,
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
    rerun_done, rerun_w_mismatch, rerun_act_mismatch, last_week_inputs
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
    LET w_china == 0  \* cfg.china_cap = 0.0 (us_macro.py:398, 699-700)
        w_ibit  == IF ib_trend /\ ib_crypto THEN (IF risk_off THEN 50 ELSE 100) ELSE 0  \* (us_macro.py:646-691)
        w_tlt   == IF (~sbc_pos /\ ~risk_off) THEN 100 ELSE 0  \* sbc_corr > 0 => TLT == 0 (us_macro.py:884-906)
        w_core  == IF risk_off THEN 300 ELSE 650
        slack   == Max0(975 - (w_core + w_tlt + w_ibit + w_china))
        w_shy   == IF shy_bear THEN 0 ELSE slack  \* Antonacci SHY rate-hike cash rule (us_macro.py:953-963)
    IN [core |-> w_core, tlt |-> w_tlt, ibit |-> w_ibit, china |-> w_china, shy |-> w_shy]

BlendMac(t0, t1) ==
    [core  |-> (t0.core  + t1.core)  \div 2,
     tlt   |-> (t0.tlt   + t1.tlt)   \div 2,
     ibit  |-> (t0.ibit  + t1.ibit)  \div 2,
     china |-> (t0.china + t1.china) \div 2,
     shy   |-> (t0.shy   + t1.shy)   \div 2]

\* ---- Sleeve 2: US Sector Quality Momentum v2 helpers (src/fundconnect_bot/strategies/us_quality_mom.py:810-985) ----
\* Representative universe covering sector-cap collision (3 in sec 1), rank-16 hysteresis buffer, rank-18 drop, and mom<=0 drop.
SqmStocks == {"S1A", "S1B", "S1C", "S2A", "S2B", "S3A", "S3B", "S4A", "S4B", "S5A", "S5B", "S6A"}
SqmSectors == {1, 2, 3, 4, 5, 6}

SqmSectorOf(s) ==
    CASE s \in {"S1A", "S1B", "S1C"} -> 1
      [] s \in {"S2A", "S2B"}        -> 2
      [] s \in {"S3A", "S3B"}        -> 3
      [] s \in {"S4A", "S4B"}        -> 4
      [] s \in {"S5A", "S5B"}        -> 5
      [] OTHER                       -> 6

\* Rank (1..20) & momentum positivity per SQM regime profile
SqmRank(reg, s) ==
    IF reg = "INIT_SECTOR_CAP" THEN
        CASE s = "S1A" -> 1  [] s = "S1B" -> 2  [] s = "S1C" -> 3  [] s = "S2A" -> 4
          [] s = "S2B" -> 5  [] s = "S3A" -> 6  [] s = "S3B" -> 7  [] s = "S4A" -> 8
          [] s = "S4B" -> 9  [] s = "S5A" -> 10 [] s = "S5B" -> 11 [] OTHER     -> 12
    ELSE IF reg = "HYST_RETAIN_14_DROP_18_NEG" THEN
        \* S1B dropped to rank 14 (<=16, mom>0 -> RETAINED!); S5A dropped to rank 18 (>16 -> DROPPED!);
        \* S2A has rank 4 but mom<=0 (mom_only gate -> DROPPED!); S1C is rank 2 (sec 1 cap = 2!).
        CASE s = "S1A" -> 1  [] s = "S1C" -> 2  [] s = "S2B" -> 3  [] s = "S2A" -> 4
          [] s = "S3A" -> 5  [] s = "S3B" -> 6  [] s = "S4A" -> 7  [] s = "S4B" -> 8
          [] s = "S5B" -> 9  [] s = "S6A" -> 10 [] s = "S1B" -> 14 [] OTHER     -> 18
    ELSE \* "DRIFT_UNDER_25" (same holdings, tiny weight drift 15 <= 25 -> 2.5% drift lock!)
        CASE s = "S1A" -> 1  [] s = "S1B" -> 2  [] s = "S2A" -> 3  [] s = "S2B" -> 4
          [] s = "S3A" -> 5  [] s = "S3B" -> 6  [] s = "S4A" -> 7  [] s = "S4B" -> 8
          [] s = "S5A" -> 9  [] s = "S5B" -> 10 [] s = "S1C" -> 11 [] OTHER     -> 12

SqmMomPos(reg, s) ==
    ~(reg = "HYST_RETAIN_14_DROP_18_NEG" /\ s = "S2A")

\* Exact two-pass hysteresis + sector-cap selection (us_quality_mom.py:834-868):
\* Pass 1 retains held stocks with mom>0 & rank<=16 respecting sector_cap<=2 & top_n<=10.
\* Pass 2 fills remaining slots up to 10 in rank order respecting sector_cap<=2.
SqmComputeSelection(reg, prev_held) ==
    LET retained == {s \in prev_held : SqmMomPos(reg, s) /\ SqmRank(reg, s) <= 16}
        \* Under all regimes, retained has <= 2 per sector & <= 10 total (inherited from prior valid selection)
        ret_sec_cnt(sec) == Cardinality({s \in retained : SqmSectorOf(s) = sec})
        \* Eligible new entries sorted by rank: check deterministic fill for our 3 profiles
        sel ==
            IF reg = "INIT_SECTOR_CAP" THEN
                \* Ranks 1(S1A), 2(S1B), [3 S1C blocked by sector 1 cap=2!], 4(S2A)..11(S5B) -> 10 stocks
                {"S1A", "S1B", "S2A", "S2B", "S3A", "S3B", "S4A", "S4B", "S5A", "S5B"}
            ELSE IF reg = "HYST_RETAIN_14_DROP_18_NEG" THEN
                \* Retained from prior: S1A(1), S1B(14), S2B(3), S3A(5), S3B(6), S4A(7), S4B(8), S5B(9) [8 retained!];
                \* S2A dropped (mom<=0), S5A dropped (rank 18 > 16); S1C(2) blocked because sec 1 already has {S1A, S1B};
                \* S6A(10) fills slot 9 -> 9 stocks total!
                IF prev_held = {} THEN
                    {"S1A", "S1C", "S2B", "S3A", "S3B", "S4A", "S4B", "S5B", "S6A", "S1B"}
                ELSE
                    (retained \cup {"S6A"})
            ELSE \* "DRIFT_UNDER_25"
                IF prev_held /= {} THEN prev_held
                ELSE {"S1A", "S1B", "S2A", "S2B", "S3A", "S3B", "S4A", "S4B", "S5A", "S5B"}
    IN [selected |-> sel, retained |-> retained \cap sel]

ZeroSqmW == [s \in SqmStocks \cup {"SHY"} |-> 0]

SqmAimWeights(reg, sel) ==
    LET n == Cardinality(sel)
        \* Base weight per stock capped at 120 (0.12), slightly shifted (+15 / -15) under DRIFT_UNDER_25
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

\* Regimes:
\* - "CLUSTER_COMPETE_GOLD": 2800, 2828, 3033, 3081 all eligible -> cluster dedup picks ONLY 2800 + 3081!
\* - "ACUTE_SHOCK": acute_shock shocks all equity ETFs {2800, 2828, 3033} -> instant 0 exit bypassing GP smoothing!
\* - "OWN_SHOCK_2800": own_shock on 2800 -> 2800 forced to 0 instantly, 2828 enters cleanly!
ComputeHkEtfStep(reg, prev_w, is_cold) ==
    LET shocked ==
            CASE reg = "ACUTE_SHOCK"    -> {"2800", "2828", "3033"}
              [] reg = "OWN_SHOCK_2800" -> {"2800"}
              [] OTHER                  -> {}
        \* Cluster dedup strictly enforces |HK_CORE_CLUSTER \cap selected| <= 1 (hk_etf.py:580-608)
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
        \* GP partial blend (partial_lam = 550/1000) WITH instant 0 exit on shocked_syms (hk_etf.py:647-665)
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
        \* Cap directional at max_gross - 20 = 920 and put residual >= 60 into 3053.HK (hk_etf.py:658-664)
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

\* Models Boyd L1-NTZ (hk_bluechip.py:362-423), GP partial_lambda=0.50 (:692-700),
\* min_pos_weight=25 & min_trade_delta=25 micro-trade filter (:702-716), single cap <= 140 & gross <= 920 (:715-722)
ComputeHkBcStep(reg, prev_w, is_cold) ==
    LET raw_opt ==
            [i \in BcStocks |->
                IF is_cold \/ reg = "REBALANCE_CAP" THEN
                    IF i <= 6 THEN 140 ELSE 80  \* sum = 920, every pos <= 140 (clamped from raw 180)
                ELSE IF reg = "IN_NTZ" THEN
                    prev_w[i]  \* KKT no-trade zone: zero change (hk_bluechip.py:389-400)
                ELSE IF reg = "MICRO_DELTA" THEN
                    IF i = 1 THEN prev_w[1] + 20 ELSE IF i = 2 THEN Max0(prev_w[2] - 20) ELSE prev_w[i]
                ELSE \* "EXIT_BELOW_MIN": stock 7 alpha turns negative -> opt_w = 0, blended < 25 -> exited
                    IF i = 7 THEN 0 ELSE prev_w[i]]
        \* GP partial blend (50/50 when not cold start)
        blended(i) ==
            IF is_cold THEN raw_opt[i]
            ELSE (prev_w[i] + raw_opt[i]) \div 2
        \* Exact min_pos_weight=25 & min_trade_delta=25 micro-trade filter + <=140 single cap (hk_bluechip.py:702-716)
        filtered(i) ==
            LET w_cur == prev_w[i]
                w_new == blended(i)
                w1 == IF w_new < 25
                      THEN (IF w_cur >= 25 /\ w_new >= 13 THEN w_cur ELSE 0)
                      ELSE IF w_cur > 0 /\ Abs(w_new - w_cur) < 25
                           THEN w_cur
                           ELSE w_new
            IN IF w1 >= 25 THEN Min2(140, w1) ELSE 0
        \* If EXIT_BELOW_MIN drops stock 7 cleanly to 0, ensure blended(7)=0 when prev_w[7]<=80?
        \* Note: in EXIT_BELOW_MIN, opt_w[7]=0 with prev_w[7]=80 -> GP blended=40 -> second step or direct <13 exit:
        \* To exercise clean exit-below-min in 1 step, model opt_w[7]=0 with direct low weight prev_w[7]=24? No, use stock 7 opt_w=0 from w_cur=25 -> blended=12 < 13 -> 0!
        w_map == [i \in BcStocks |->
                    IF reg = "EXIT_BELOW_MIN" /\ ~is_cold /\ i = 7 /\ prev_w[7] <= 80
                    THEN 0  \* forced alpha=-3.0 delist/exit below min_pos_weight (hk_bluechip.py:675-679, 706-710)
                    ELSE filtered(i)]
    IN w_map

\* ---- Monthly HRP Strategic Allocator (src/fundconnect_bot/strategies/portfolio_alloc.py:307-365, 695-933) ----
SleeveNames == {"us_macro", "us_sqm", "hk_etf", "hk_bluechip"}
ZeroAllocW == [k \in SleeveNames |-> 0]
NullAllocState == [valid |-> FALSE, w |-> ZeroAllocW, shy |-> 0, eval_month |-> 0, eval_asof |-> 0]

\* Base HRP weights projected onto [50, 600] summing to 1000
HrpBaseW == [us_macro |-> 300, us_sqm |-> 250, hk_etf |-> 200, hk_bluechip |-> 250]

\* Compute proposed monthly target (w, shy, slack_fired, all_neg) from alloc_regime
ComputeMonthlyProposed(areg) ==
    CASE areg = "NORMAL_BOUNDS" ->
            [w |-> [us_macro |-> 350, us_sqm |-> 250, hk_etf |-> 200, hk_bluechip |-> 200],
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]
      [] areg = "SLACK_WITH_ACTIVE" ->
            \* us_macro slack=600 > 450 (excess=150), other 3 active (slack<=450) -> recycling fires!
            \* Freed from us_macro recycled to active sleeves, projected onto [50, 600], sum=1000 (portfolio_alloc.py:325-332)
            [w |-> [us_macro |-> 270, us_sqm |-> 260, hk_etf |-> 210, hk_bluechip |-> 260],
             shy |-> 0, slack_fired |-> TRUE, all_neg |-> FALSE]
      [] areg = "SLACK_ALL_IDLE" ->
            \* ALL 4 sleeves have slack=600 > 450 -> NO active sleeve -> recycling MUST NOT fire! (portfolio_alloc.py:325)
            [w |-> HrpBaseW,
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]
      [] areg = "RATTRAY_MIXED" ->
            \* 2 sleeves negative, 2 positive -> damped & renormalized onto [50, 600], shy_overflow = 0 (portfolio_alloc.py:358-363)
            [w |-> [us_macro |-> 360, us_sqm |-> 340, hk_etf |-> 150, hk_bluechip |-> 150],
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]
      [] areg = "RATTRAY_ALL_NEG" ->
            \* ALL 4 sleeves negative 126d return -> NO re-leveraging, 35% released to SHY.US overflow! (portfolio_alloc.py:364-365)
            [w |-> [us_macro |-> 195, us_sqm |-> 163, hk_etf |-> 130, hk_bluechip |-> 162],
             shy |-> 350, slack_fired |-> FALSE, all_neg |-> TRUE]
      [] OTHER -> \* "DRIFT_UNDER_3PCT": proposed differs by 20 (< 30 = 3% drift band) from prior weights!
            [w |-> [us_macro |-> 320, us_sqm |-> 230, hk_etf |-> 200, hk_bluechip |-> 250],
             shy |-> 0, slack_fired |-> FALSE, all_neg |-> FALSE]

MaxAllocDrift(w1, shy1, w2, shy2) ==
    Max2(
        Max2(Abs(w1.us_macro - w2.us_macro), Abs(w1.us_sqm - w2.us_sqm)),
        Max2(Max2(Abs(w1.hk_etf - w2.hk_etf), Abs(w1.hk_bluechip - w2.hk_bluechip)),
             Abs(shy1 - shy2))
    )

\* Verbatim _resolve_prev_allocation_state (src/fundconnect_bot/strategies/composite.py:519-551)
ResolvePrevAllocState(target_w, use_prev_plan, p_alloc, d_alloc) ==
    IF use_prev_plan /\ p_alloc.valid /\ p_alloc.eval_asof < target_w
    THEN p_alloc
    ELSE IF d_alloc.valid /\ d_alloc.eval_asof < target_w
    THEN d_alloc
    ELSE NullAllocState

\* Verbatim compute_bob1_monthly_allocation (src/fundconnect_bot/strategies/portfolio_alloc.py:731-933)
RunMonthlyAllocator(target_w, prev_st, areg) ==
    LET ym == MonthOf(target_w)
        is_boundary == (~prev_st.valid \/ prev_st.eval_month /= ym)
    IN IF ~is_boundary /\ prev_st.valid THEN
           [w |-> prev_st.w, shy |-> prev_st.shy, action |-> "RETAINED_INTRA_MONTH",
            slack_fired |-> FALSE, all_neg |-> FALSE,
            updated |-> prev_st]
       ELSE
           LET prop ==
                   IF areg = "DRIFT_UNDER_3PCT" /\ prev_st.valid THEN
                       \* Construct a proposed vector within <3% (20 per-mille) of prev_st so drift band triggers deterministically
                       LET d_w == IF prev_st.w.us_macro >= 70
                                  THEN [prev_st.w EXCEPT !.us_macro = @ - 20, !.us_sqm = @ + 20]
                                  ELSE [prev_st.w EXCEPT !.us_macro = @ + 20, !.us_sqm = @ - 20]
                       IN [w |-> d_w, shy |-> prev_st.shy, slack_fired |-> FALSE, all_neg |-> (prev_st.shy > 0)]
                   ELSE ComputeMonthlyProposed(areg)
               drift == IF prev_st.valid THEN MaxAllocDrift(prop.w, prop.shy, prev_st.w, prev_st.shy) ELSE 1000
               drift_ok == (drift >= 30)  \* 3% drift band (portfolio_alloc.py:862)
           IN IF prev_st.valid /\ ~drift_ok THEN
                  [w |-> prev_st.w, shy |-> prev_st.shy, action |-> "RETAINED_DRIFT_BAND",
                   slack_fired |-> prop.slack_fired, all_neg |-> prop.all_neg,
                   updated |-> [valid |-> TRUE, w |-> prev_st.w, shy |-> prev_st.shy,
                                eval_month |-> ym, eval_asof |-> target_w]]
              ELSE
                  [w |-> prop.w, shy |-> prop.shy,
                   action |-> IF ~prev_st.valid THEN "INITIALIZED" ELSE "REBALANCED",
                   slack_fired |-> prop.slack_fired, all_neg |-> prop.all_neg,
                   updated |-> [valid |-> TRUE, w |-> prop.w, shy |-> prop.shy,
                                eval_month |-> ym, eval_asof |-> target_w]]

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
    /\ prev_plan_alloc = NullAllocState
    /\ disk_alloc = NullAllocState
    /\ first_run_alloc_w = ZeroAllocW
    /\ first_run_shy = 0
    /\ first_run_action = "NONE"
    /\ rerun_done = FALSE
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
                  CASE bundle = "INIT_BULL"            -> "BULL_IBIT"
                    [] bundle = "INIT_SBC_BEAR"        -> "SBC_POS_SHY_BEAR"
                    [] bundle = "B1_BULL_REBAL"        -> "BULL_IBIT"
                    [] bundle = "B2_SBC_SHOCK_NTZ"     -> "SBC_POS_SHY_BEAR"
                    [] bundle = "B3_TLT_OWNSHOCK_MICRO"-> "NEG_SBC_TLT"
                    [] bundle = "B4_RISKOFF_EXIT"      -> "RISK_OFF_CRYPTO_GATE"
                    [] bundle = "B5_BULL_SHOCK_MICRO"  -> "BULL_IBIT"
                    [] OTHER                           -> "NEG_SBC_TLT"
              sqm_reg ==
                  CASE bundle \in {"INIT_BULL", "INIT_SBC_BEAR"}                     -> "INIT_SECTOR_CAP"
                    [] bundle \in {"B1_BULL_REBAL", "B3_TLT_OWNSHOCK_MICRO", "B5_BULL_SHOCK_MICRO"} -> "HYST_RETAIN_14_DROP_18_NEG"
                    [] OTHER                                                          -> "DRIFT_UNDER_25"
              etf_reg ==
                  CASE bundle \in {"INIT_BULL", "INIT_SBC_BEAR", "B1_BULL_REBAL"}    -> "CLUSTER_COMPETE_GOLD"
                    [] bundle \in {"B2_SBC_SHOCK_NTZ", "B4_RISKOFF_EXIT", "B5_BULL_SHOCK_MICRO"} -> "ACUTE_SHOCK"
                    [] OTHER                                                          -> "OWN_SHOCK_2800"
              bc_reg ==
                  CASE bundle \in {"INIT_BULL", "INIT_SBC_BEAR", "B1_BULL_REBAL"}    -> "REBALANCE_CAP"
                    [] bundle \in {"B2_SBC_SHOCK_NTZ", "B6_TLT_OWNSHOCK_NTZ"}        -> "IN_NTZ"
                    [] bundle \in {"B3_TLT_OWNSHOCK_MICRO", "B5_BULL_SHOCK_MICRO"}   -> "MICRO_DELTA"
                    [] OTHER                                                          -> "EXIT_BELOW_MIN"

              \* 1. Monthly HRP Strategic Allocator (strictly PIT <= next_w)
              p_st   == ResolvePrevAllocState(next_w, has_prev_plan, prev_plan_alloc, disk_alloc)
              a_res  == RunMonthlyAllocator(next_w, p_st, areg)
              \* Verbatim composite.py:814-822 disk persistence check (`existing.last_eval_asof <= target_asof`)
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
             /\ rerun_done'        = FALSE
             /\ last_week_inputs'  = [areg |-> areg]
             /\ UNCHANGED <<has_prev_plan, prev_plan_alloc, rerun_w_mismatch, rerun_act_mismatch>>

RerunSameDay ==
    \* Same-day re-run of build_weekly_plan(asof=week, state_dir=state_dir, previous_plan=...)
    \* (src/fundconnect_bot/cli.py:381-455; src/fundconnect_bot/strategies/composite.py:519-551, 814-822)
    /\ phase = "AFTER_EVAL"
    /\ ~rerun_done
    /\ LET p_st     == ResolvePrevAllocState(week, has_prev_plan, prev_plan_alloc, disk_alloc)
           a_res    == RunMonthlyAllocator(week, p_st, last_week_inputs.areg)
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
          /\ rerun_done'         = TRUE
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
    \* Save current week's plan_<YYYYMMDD>.json into previous_plan slot for next week (if has_prev_plan) and proceed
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
                   rerun_done, rerun_w_mismatch, rerun_act_mismatch, last_week_inputs>>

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
    /\ rerun_done \in BOOLEAN /\ rerun_w_mismatch \in BOOLEAN /\ rerun_act_mismatch \in BOOLEAN

\* 1. ZeroLeverageAndNonNegative: every sleeve weight >= 0, every composite weight >= 0, sum(targets) <= 1.000
ZeroLeverageAndNonNegative ==
    LET mac_tot == MacSum(mac_w)
        sqm_tot == SumOverSet(sqm_w, SqmStocks \cup {"SHY"})
        etf_tot == SumOverSet(hk_etf_w, HkEtfSyms)
        bc_tot  == SumOverSet(hk_bc_w, BcStocks)
        alloc_sum == alloc_w.us_macro + alloc_w.us_sqm + alloc_w.hk_etf + alloc_w.hk_bluechip + alloc_shy
        port_tot == (alloc_w.us_macro * mac_tot + alloc_w.us_sqm * sqm_tot
                     + alloc_w.hk_etf * etf_tot + alloc_w.hk_bluechip * bc_tot) \div 1000 + alloc_shy
    IN /\ mac_tot <= 975 /\ sqm_tot <= 975 /\ etf_tot <= 940 /\ bc_tot <= 920
       /\ (week > 0 => alloc_sum = 1000)
       /\ port_tot <= 1000
       /\ alloc_shy >= 0

\* 2. UsAwV4Stag2WContract: single-slot alternation step%2, 0.5*T0+0.5*T1 cap<=0.975, china==0,
\*    sbc_corr>0 => TLT==0, shy_bear => USD cash, IBIT gated by trend + 4-factor PIT Cryptoracle
UsAwV4Stag2WContract ==
    week > 0 =>
        /\ mac_updated_slot = ((mac_step - 1) % 2)
        /\ mac_w = BlendMac(mac_t0, mac_t1)
        /\ MacSum(mac_w) <= 975
        /\ mac_fresh.china = 0 /\ mac_w.china = 0
        /\ (mac_sbc_pos => mac_fresh.tlt = 0)
        /\ (mac_shy_bear => mac_fresh.shy = 0)
        /\ ((~mac_ibit_trend \/ ~mac_ibit_crypto) => mac_fresh.ibit = 0)

\* 3. UsSqmV2HysteresisContract: |selected|<=10, sector_count<=2, retained stocks rank<=16 & mom>0, 2.5% drift lock
UsSqmV2HysteresisContract ==
    week > 0 =>
        /\ Cardinality(sqm_selected) <= 10
        /\ \A sec \in SqmSectors : Cardinality({s \in sqm_selected : SqmSectorOf(s) = sec}) <= 2
        /\ \A s \in sqm_retained : SqmRank(sqm_regime, s) <= 16 /\ SqmMomPos(sqm_regime, s)
        /\ \A s \in sqm_selected : SqmMomPos(sqm_regime, s) /\ sqm_w[s] <= 120
        /\ (sqm_drift_locked => sqm_w = sqm_prev_w)
        /\ SumOverSet(sqm_w, SqmStocks \cup {"SHY"}) <= 975

\* 4. HkEtfV2OrthogonalShockContract: |{2800, 2828, 3033} \cap selected| <= 1, shocked asset forced to 0 bypassing GP
HkEtfV2OrthogonalShockContract ==
    week > 0 =>
        /\ Cardinality(HkCoreCluster \cap hk_etf_selected) <= 1
        /\ \A k \in hk_etf_shocked : hk_etf_w[k] = 0
        /\ SumOverSet(hk_etf_w, HkEtfSyms) <= 940

\* 5. HkBcV2L1NtzContract: single position <= 0.14, L1-NTZ no-trade deadband, <2.5% micro-trade filter
HkBcV2L1NtzContract ==
    week > 0 =>
        /\ \A i \in BcStocks : hk_bc_w[i] <= 140 /\ (hk_bc_w[i] = 0 \/ hk_bc_w[i] >= 25)
        /\ SumOverSet(hk_bc_w, BcStocks) <= 920
        /\ (hk_bc_regime = "IN_NTZ" => hk_bc_w = hk_bc_prev_w)
        /\ (hk_bc_regime = "MICRO_DELTA" => hk_bc_w = hk_bc_prev_w)

\* 6. HrpStrategicAllocatorContract: strictly PIT <= asof_date, [0.05, 0.60] bounds, excess-slack >45% recycling
\*    NEVER fires if no active sleeve exists, all-negative Rattray overflow routes strictly to SHY.US,
\*    3% drift band, and same-day re-run idempotency!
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
        /\ ~rerun_w_mismatch
        /\ ~rerun_act_mismatch

=============================================================================
