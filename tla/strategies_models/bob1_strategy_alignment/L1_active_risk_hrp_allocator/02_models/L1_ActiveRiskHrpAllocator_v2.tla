-------------------- MODULE L1_ActiveRiskHrpAllocator_v2 --------------------
EXTENDS Integers, FiniteSets, TLC

\* ============================ var <-> code map ============================
\* POST-FIX SPEC (v2) retiring Candidate L1-A:
\*   - Fix L1-A: src/fundconnect_bot/strategies/composite.py:816-861 reads on-disk `bob1_sleeve_history.json` `last_date`
\*               (`is_live_or_newer = existing_hist_last is None or target_asof >= existing_hist_last`)
\*               and gates BOTH `bob1_sleeve_history.json` AND `bob1_allocation_state.json` saves on
\*               `is_live_or_newer`, preventing out-of-order historical backfills (`bf_w < live_hist_last`)
\*               from clobbering live intra-month `bob1_allocation_state.json`.
\*
\* Weight & volatility scaling: integer per-mille units (1000 == 1.000, 600 == 0.600,
\*   350 == 0.350, 200 == 0.200, 100 == 0.100, 50 == 0.050, 30 == 0.030).
\*
\* CONSTANTS
\*   MaxWeeks           - multi-week / multi-month lifecycle horizon (3 primary: M1W1, M1W2, M2W1; 4 scale: +M2W2)
\*   MaxSameDayReruns   - max repeated same-day re-runs per week (1 primary; 2 scale)
\*   MaxSameDaySwitches - max operator mode switches on the SAME asof date (1 primary & scale)
\*   MaxBackfills       - max out-of-order historical backfill dry-runs against live state_dir (1 primary & scale)
\*   Modes              - AllocatorMode domain {"active_risk_hrp", "hrp_strategic", "minvar_lw"}
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:58-84)
\*   HasPrevPlanModes   - BOOLEAN domain modeling CLI intact plans/ (TRUE) vs state_dir-only (FALSE)
\*                        (src/fundconnect_bot/cli.py:368-379, 393; src/fundconnect_bot/strategies/composite.py:522-572)
\*   ActiveVolFloor     - DEFAULT_ACTIVE_VOL_FLOOR in per-mille (350 == 0.35; 0 < ActiveVolFloor <= 1000)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:64, 198-199, 845-846)
\*   Regimes            - market/slack/trend regimes covering warmup (<25d), cash-trap HK (85% slack),
\*                        100% all-cash boundary (denominator safety), all-negative 126d Rattray stress,
\*                        <3% drift-band retention, and balanced active markets
\*
\* VARIABLES
\*   week               - current live asof_date week index in 0..MaxWeeks (w<=2 -> M1, w>=3 -> M2)
\*                        DENOTES: content boundary for weekly plan cutoff asof_date
\*   phase              - lifecycle phase in {"EVAL_WEEK", "AFTER_EVAL", "DONE"}
\*                        DENOTES: weekly evaluation vs same-day retries/switches/backfills vs terminal
\*   has_prev_plan      - whether strictly older previous_plan (plan_*.json) is supplied
\*                        (src/fundconnect_bot/cli.py:393, 444; src/fundconnect_bot/strategies/composite.py:536)
\*   active_mode        - live AllocatorMode requested for current week
\*                        (src/fundconnect_bot/cli.py:423, 721-726; src/fundconnect_bot/strategies/composite.py:589)
\*   max_hist_used      - PIT causality watermark (must stay <= week)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:660-662, 863)
\*   disk_hist_last     - persisted `last_date` of `state_dir/bob1_sleeve_history.json`
\*                        (src/fundconnect_bot/strategies/composite.py:817-849;
\*                         src/fundconnect_bot/strategies/portfolio_alloc.py:1517-1523)
\*                        DENOTES: high-water progress boundary of live state_dir
\*   week_regs          - deterministic historical regime map [1..MaxWeeks -> Regimes \cup {"NONE"}]
\*                        so historical backfills at bf_w observe the exact historical data of bf_w
\*   alloc_w            - live 4-sleeve weights [us_macro, us_sqm, hk_etf, hk_bluechip] in per-mille
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:1047-1100)
\*   alloc_shy          - live Rattray SHY overflow weight (must be 0 for active_risk_hrp & minvar_lw)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:456-457, 948, 953;
\*                         src/fundconnect_bot/strategies/composite.py:875-882)
\*   alloc_action       - last allocator action in {"NONE","INITIALIZED","REBALANCED","RETAINED_DRIFT_BAND","RETAINED_INTRA_MONTH"}
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:878, 1065, 1096)
\*   alloc_eval_month   - updated_state.last_eval_month (0 = none, 1 = M1, 2 = M2)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:501)
\*   alloc_eval_asof    - updated_state.last_eval_asof (0 = none, 1..MaxWeeks)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:502)
\*   last_used_cov      - witness: TRUE iff last eval entered covariance/HRP solver
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:904-948)
\*   last_raw_vols      - 4-sleeve annualized raw LW vols (>= 50)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:152, 915)
\*   last_slacks        - 4-sleeve trailing 126d mean defensive slacks in 0..1000
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:217-218, 920-925)
\*   last_inv_fracs     - 4-sleeve invested fractions Max2(1000 - slack, ActiveVolFloor)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:221, 926)
\*   last_act_vols      - 4-sleeve active vols (raw_vol * 1000 \div inv_frac)
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:222, 941)
\*   last_w_raw_hrp     - counterfactual raw-vol HRP weights (witness for de-cash-trap monotonicity)
\*   last_w_act_hrp     - active-vol HRP weights (witness for de-cash-trap monotonicity)
\*   last_corr_kept     - correlation-matrix preservation witness
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:220, 223)
\*   prev_plan_alloc    - shallow AllocationState embedded in strictly older previous_plan (plan_*.json)
\*                        (src/fundconnect_bot/strategies/composite.py:536-546)
\*   disk_alloc         - persisted AllocationState (with shallow O(1) prior_state) in state_dir/bob1_allocation_state.json
\*                        (src/fundconnect_bot/strategies/portfolio_alloc.py:496-565;
\*                         src/fundconnect_bot/strategies/composite.py:548-572, 850-861)
\*   first_run_*        - Run-1 outputs for (week, active_mode) same-day idempotency verification
\*   rerun_count, switch_count, backfill_count - bounded fault/retry counters
\*   *_mismatch, mode_leak_witness, backfill_clobbered, backfill_pit_bad - semantic witnesses
\*
\* ACTIONS
\*   EvalWeekPlan       - advance week and run build_weekly_plan under chosen mode & regime
\*                        (src/fundconnect_bot/strategies/composite.py:660-899)
\*   RerunSameDay       - re-run build_weekly_plan on same week & same active_mode
\*                        (src/fundconnect_bot/cli.py:382-454; src/fundconnect_bot/strategies/composite.py:522-572, 816-861)
\*   SwitchModeSameDay  - operator switches AllocatorMode on same week & re-generates plan
\*                        (src/fundconnect_bot/cli.py:382-454; src/fundconnect_bot/strategies/composite.py:522-572, 816-861)
\*   HistoricalBackfill - out-of-order historical --asof < week run against live state_dir (Fix L1-A guard)
\*                        (src/fundconnect_bot/strategies/composite.py:816-861)
\*   CommitAndContinue  - publish current week's plan into prev_plan_alloc and advance or finish
\*   Terminate          - terminal stutter at phase = "DONE" (enables TLC deadlock checking)
\* FAULTS MODELED: repeated same-day re-runs, state_dir-only runs (missing plans/), mid-lifecycle &
\*   same-day allocator mode switches (hrp_strategic <-> active_risk_hrp <-> minvar_lw), out-of-order
\*   historical backfill invocations against live state_dir, 100% all-cash slack boundary, and
\*   all-negative 126d bear market stress.
\* =========================================================================

CONSTANTS
    MaxWeeks,
    MaxSameDayReruns,
    MaxSameDaySwitches,
    MaxBackfills,
    Modes,
    HasPrevPlanModes,
    ActiveVolFloor,
    Regimes

VARIABLES
    week,
    phase,
    has_prev_plan,
    active_mode,
    max_hist_used,
    disk_hist_last,
    week_regs,
    alloc_w,
    alloc_shy,
    alloc_action,
    alloc_eval_month,
    alloc_eval_asof,
    last_used_cov,
    last_raw_vols,
    last_slacks,
    last_inv_fracs,
    last_act_vols,
    last_w_raw_hrp,
    last_w_act_hrp,
    last_corr_kept,
    prev_plan_alloc,
    disk_alloc,
    first_run_w,
    first_run_shy,
    first_run_action,
    first_run_mode,
    rerun_count,
    switch_count,
    backfill_count,
    rerun_w_mismatch,
    rerun_act_mismatch,
    rerun_mode_mismatch,
    mode_leak_witness,
    backfill_clobbered,
    backfill_pit_bad

vars == <<
    week, phase, has_prev_plan, active_mode, max_hist_used, disk_hist_last, week_regs,
    alloc_w, alloc_shy, alloc_action, alloc_eval_month, alloc_eval_asof,
    last_used_cov, last_raw_vols, last_slacks, last_inv_fracs,
    last_act_vols, last_w_raw_hrp, last_w_act_hrp, last_corr_kept,
    prev_plan_alloc, disk_alloc,
    first_run_w, first_run_shy, first_run_action, first_run_mode,
    rerun_count, switch_count, backfill_count,
    rerun_w_mismatch, rerun_act_mismatch, rerun_mode_mismatch,
    mode_leak_witness, backfill_clobbered, backfill_pit_bad
>>

Abs(x) == IF x >= 0 THEN x ELSE -x
Min2(a, b) == IF a <= b THEN a ELSE b
Max2(a, b) == IF a >= b THEN a ELSE b
Clamp(x, lo, hi) == Min2(hi, Max2(lo, x))

MonthOf(w) == IF w <= 2 THEN 1 ELSE 2

SleeveNames == {"us_macro", "us_sqm", "hk_etf", "hk_bluechip"}
ZeroVec == [k \in SleeveNames |-> 0]
WarmupPrior == [us_macro |-> 350, us_sqm |-> 350, hk_etf |-> 200, hk_bluechip |-> 100]

NullShallow == [
    valid      |-> FALSE,
    mode       |-> "NONE",
    w          |-> ZeroVec,
    shy        |-> 0,
    eval_month |-> 0,
    eval_asof  |-> 0
]

NullDiskAlloc == [
    valid      |-> FALSE,
    mode       |-> "NONE",
    w          |-> ZeroVec,
    shy        |-> 0,
    eval_month |-> 0,
    eval_asof  |-> 0,
    prior      |-> NullShallow
]

ToShallow(st) == [
    valid      |-> st.valid,
    mode       |-> st.mode,
    w          |-> st.w,
    shy        |-> st.shy,
    eval_month |-> st.eval_month,
    eval_asof  |-> st.eval_asof
]

RegimeSpec(reg) ==
    CASE reg = "WARMUP" ->
            [n_obs   |-> 10,
             raw_v   |-> [us_macro |-> 100, us_sqm |-> 150, hk_etf |-> 150, hk_bluechip |-> 180],
             slacks  |-> [us_macro |-> 100, us_sqm |-> 100, hk_etf |-> 200, hk_bluechip |-> 200],
             all_neg |-> FALSE]
      [] reg = "CASH_TRAP_HK" ->
            [n_obs   |-> 150,
             raw_v   |-> [us_macro |-> 100, us_sqm |-> 150, hk_etf |-> 50, hk_bluechip |-> 150],
             slacks  |-> [us_macro |-> 200, us_sqm |-> 100, hk_etf |-> 850, hk_bluechip |-> 200],
             all_neg |-> FALSE]
      [] reg = "ALL_CASH_BOUNDARY" ->
            [n_obs   |-> 150,
             raw_v   |-> [us_macro |-> 50, us_sqm |-> 50, hk_etf |-> 50, hk_bluechip |-> 50],
             slacks  |-> [us_macro |-> 1000, us_sqm |-> 1000, hk_etf |-> 1000, hk_bluechip |-> 1000],
             all_neg |-> FALSE]
      [] reg = "ALL_NEG_RATTRAY" ->
            [n_obs   |-> 150,
             raw_v   |-> [us_macro |-> 90, us_sqm |-> 160, hk_etf |-> 80, hk_bluechip |-> 200],
             slacks  |-> [us_macro |-> 250, us_sqm |-> 100, hk_etf |-> 750, hk_bluechip |-> 400],
             all_neg |-> TRUE]
      [] reg = "DRIFT_UNDER_3PCT" ->
            [n_obs   |-> 150,
             raw_v   |-> [us_macro |-> 100, us_sqm |-> 140, hk_etf |-> 140, hk_bluechip |-> 180],
             slacks  |-> [us_macro |-> 150, us_sqm |-> 100, hk_etf |-> 250, hk_bluechip |-> 200],
             all_neg |-> FALSE]
      [] OTHER ->
            [n_obs   |-> 150,
             raw_v   |-> [us_macro |-> 100, us_sqm |-> 150, hk_etf |-> 180, hk_bluechip |-> 200],
             slacks  |-> [us_macro |-> 100, us_sqm |-> 50, hk_etf |-> 150, hk_bluechip |-> 100],
             all_neg |-> FALSE]

\* Verbatim build_active_risk_lw_cov volatility scaling (src/fundconnect_bot/strategies/portfolio_alloc.py:185-224)
InvestedFracs(slacks) ==
    [k \in SleeveNames |-> Max2(1000 - Clamp(slacks[k], 0, 1000), ActiveVolFloor)]

ActiveVols(raw_v, inv_f) ==
    [k \in SleeveNames |-> (raw_v[k] * 1000) \div inv_f[k]]

Sum4(v) == v.us_macro + v.us_sqm + v.hk_etf + v.hk_bluechip

AbsorbRem(c, rem) ==
    IF rem = 0 THEN c
    ELSE LET k == CHOOSE s \in SleeveNames : c[s] + rem >= 50 /\ c[s] + rem <= 600
         IN [c EXCEPT ![k] = @ + rem]

DistributeResidual(c1, d1) ==
    IF d1 = 0 THEN c1
    ELSE IF d1 > 0 THEN
        LET free_hi == {k \in SleeveNames : c1[k] < 600}
            add == d1 \div Cardinality(free_hi)
        IN [k \in SleeveNames |-> IF k \in free_hi THEN Min2(600, c1[k] + add) ELSE c1[k]]
    ELSE
        LET free_lo == {k \in SleeveNames : c1[k] > 50}
            sub == (-d1) \div Cardinality(free_lo)
        IN [k \in SleeveNames |-> IF k \in free_lo THEN Max2(50, c1[k] - sub) ELSE c1[k]]

ProjectBox1000(raw_w) ==
    LET c1 == [k \in SleeveNames |-> Clamp(raw_w[k], 50, 600)]
        c2 == DistributeResidual(c1, 1000 - Sum4(c1))
    IN AbsorbRem(c2, 1000 - Sum4(c2))

NormIv(iv) ==
    LET tot_iv == Sum4(iv)
    IN [k \in SleeveNames |-> (iv[k] * 1000) \div tot_iv]

SolveHrpFromVols(vols) ==
    ProjectBox1000(NormIv([k \in SleeveNames |-> 100000000 \div (vols[k] * vols[k])]))

ComputeModeProposal(req_mode, prev_st, reg) ==
    LET rs        == RegimeSpec(reg)
        inv_f     == InvestedFracs(rs.slacks)
        act_v     == ActiveVols(rs.raw_v, inv_f)
        w_raw_hrp == IF rs.n_obs < 25 THEN WarmupPrior ELSE SolveHrpFromVols(rs.raw_v)
        w_act_hrp == IF rs.n_obs < 25 THEN WarmupPrior ELSE SolveHrpFromVols(act_v)
        damped    == [k \in SleeveNames |-> (w_raw_hrp[k] * 650) \div 1000]
        is_drift  == (rs.n_obs >= 25 /\ reg = "DRIFT_UNDER_3PCT" /\ prev_st.valid /\ prev_st.shy = 0)
        drift_w   == IF is_drift THEN
                         IF prev_st.w.us_macro >= 70 /\ prev_st.w.us_sqm <= 580
                         THEN [prev_st.w EXCEPT !.us_macro = @ - 20, !.us_sqm = @ + 20]
                         ELSE [prev_st.w EXCEPT !.us_macro = @ + 20, !.us_sqm = @ - 20]
                     ELSE ZeroVec
        use_rattray == (rs.n_obs >= 25 /\ ~is_drift /\ req_mode = "hrp_strategic" /\ rs.all_neg)
        w_out     == IF rs.n_obs < 25 THEN WarmupPrior
                     ELSE IF is_drift THEN drift_w
                     ELSE IF req_mode = "active_risk_hrp" THEN w_act_hrp
                     ELSE IF use_rattray THEN damped
                     ELSE w_raw_hrp
        shy_out   == IF use_rattray THEN 1000 - Sum4(damped) ELSE 0
        used_c    == (rs.n_obs >= 25 /\ ~is_drift)
    IN [w |-> w_out, shy |-> shy_out, used_cov |-> used_c,
        raw_v |-> rs.raw_v, slacks |-> rs.slacks, inv_f |-> inv_f, act_v |-> act_v,
        w_raw_hrp |-> w_raw_hrp, w_act_hrp |-> w_act_hrp, corr_kept |-> TRUE]

MaxAllocDrift(w1, shy1, w2, shy2) ==
    Max2(
        Max2(Abs(w1.us_macro - w2.us_macro), Abs(w1.us_sqm - w2.us_sqm)),
        Max2(Max2(Abs(w1.hk_etf - w2.hk_etf), Abs(w1.hk_bluechip - w2.hk_bluechip)),
             Abs(shy1 - shy2))
    )

\* Verbatim _resolve_prev_allocation_state (src/fundconnect_bot/strategies/composite.py:522-572)
ResolvePrevAllocState(target_w, use_prev_plan, req_mode, p_alloc, d_alloc) ==
    IF use_prev_plan /\ p_alloc.valid /\ p_alloc.eval_asof < target_w /\ p_alloc.mode = req_mode
    THEN p_alloc
    ELSE IF d_alloc.valid /\ d_alloc.mode = req_mode /\ d_alloc.eval_asof < target_w
    THEN ToShallow(d_alloc)
    ELSE IF d_alloc.valid /\ d_alloc.mode = req_mode /\ d_alloc.eval_asof = target_w
    THEN IF d_alloc.prior.valid /\ d_alloc.prior.mode = req_mode /\ d_alloc.prior.eval_asof < target_w
         THEN d_alloc.prior
         ELSE NullShallow
    ELSE NullShallow

\* Verbatim compute_bob1_monthly_allocation (src/fundconnect_bot/strategies/portfolio_alloc.py:808-1120)
WrapMonthlyResult(ym, target_w, req_mode, prev_st, next_prior, prop) ==
    LET drift    == IF prev_st.valid THEN MaxAllocDrift(prop.w, prop.shy, prev_st.w, prev_st.shy) ELSE 1000
        drift_ok == (drift >= 30)  \* 3% drift band (src/fundconnect_bot/strategies/portfolio_alloc.py:1021)
        retained == (prev_st.valid /\ ~drift_ok)
        w_fin    == IF retained THEN prev_st.w ELSE prop.w
        shy_fin  == IF retained THEN prev_st.shy ELSE prop.shy
        act_fin  == IF retained THEN "RETAINED_DRIFT_BAND"
                    ELSE IF ~prev_st.valid THEN "INITIALIZED" ELSE "REBALANCED"
    IN [w |-> w_fin, shy |-> shy_fin, action |-> act_fin,
        used_cov |-> prop.used_cov,
        raw_v |-> prop.raw_v, slacks |-> prop.slacks, inv_f |-> prop.inv_f, act_v |-> prop.act_v,
        w_raw_hrp |-> prop.w_raw_hrp, w_act_hrp |-> prop.w_act_hrp, corr_kept |-> prop.corr_kept,
        updated |-> [valid |-> TRUE, mode |-> req_mode, w |-> w_fin, shy |-> shy_fin,
                     eval_month |-> ym, eval_asof |-> target_w, prior |-> next_prior]]

RunMonthlyAllocator(target_w, req_mode, prev_st, prev_disk_prior, reg) ==
    LET ym == MonthOf(target_w)
        is_boundary == (~prev_st.valid \/ prev_st.eval_month /= ym)
        next_prior ==
            IF ~prev_st.valid THEN NullShallow
            ELSE IF prev_st.eval_asof /= target_w THEN ToShallow(prev_st)
            ELSE IF prev_disk_prior.valid /\ prev_disk_prior.mode = req_mode
                 THEN prev_disk_prior
                 ELSE NullShallow
    IN IF ~is_boundary /\ prev_st.valid THEN
           [w |-> prev_st.w, shy |-> prev_st.shy, action |-> "RETAINED_INTRA_MONTH",
            used_cov |-> FALSE,
            raw_v |-> ZeroVec, slacks |-> ZeroVec, inv_f |-> ZeroVec, act_v |-> ZeroVec,
            w_raw_hrp |-> ZeroVec, w_act_hrp |-> ZeroVec, corr_kept |-> TRUE,
            updated |-> [valid |-> TRUE, mode |-> prev_st.mode, w |-> prev_st.w, shy |-> prev_st.shy,
                         eval_month |-> prev_st.eval_month, eval_asof |-> prev_st.eval_asof,
                         prior |-> IF prev_disk_prior.valid /\ prev_disk_prior.mode = prev_st.mode
                                   THEN prev_disk_prior ELSE NullShallow]]
       ELSE WrapMonthlyResult(ym, target_w, req_mode, prev_st, next_prior,
                              ComputeModeProposal(req_mode, prev_st, reg))

\* Verbatim FIXED src/fundconnect_bot/strategies/composite.py:816-861 disk persistence guard (Fix L1-A: gates on is_live_or_newer!)
PersistDiskAllocV2(target_w, updated, d_alloc, hist_last) ==
    LET is_live_or_newer == (hist_last = 0 \/ target_w >= hist_last)
    IN IF is_live_or_newer /\ (~d_alloc.valid \/ d_alloc.eval_asof <= target_w)
       THEN updated
       ELSE d_alloc

Init ==
    /\ week = 0
    /\ phase = "EVAL_WEEK"
    /\ has_prev_plan \in HasPrevPlanModes
    /\ active_mode = "NONE"
    /\ max_hist_used = 0
    /\ disk_hist_last = 0
    /\ week_regs = [w \in 1..MaxWeeks |-> "NONE"]
    /\ alloc_w = ZeroVec
    /\ alloc_shy = 0
    /\ alloc_action = "NONE"
    /\ alloc_eval_month = 0
    /\ alloc_eval_asof = 0
    /\ last_used_cov = FALSE
    /\ last_raw_vols = ZeroVec
    /\ last_slacks = ZeroVec
    /\ last_inv_fracs = ZeroVec
    /\ last_act_vols = ZeroVec
    /\ last_w_raw_hrp = ZeroVec
    /\ last_w_act_hrp = ZeroVec
    /\ last_corr_kept = TRUE
    /\ prev_plan_alloc = NullShallow
    /\ disk_alloc = NullDiskAlloc
    /\ first_run_w = ZeroVec
    /\ first_run_shy = 0
    /\ first_run_action = "NONE"
    /\ first_run_mode = "NONE"
    /\ rerun_count = 0
    /\ switch_count = 0
    /\ backfill_count = 0
    /\ rerun_w_mismatch = FALSE
    /\ rerun_act_mismatch = FALSE
    /\ rerun_mode_mismatch = FALSE
    /\ mode_leak_witness = FALSE
    /\ backfill_clobbered = FALSE
    /\ backfill_pit_bad = FALSE

EvalWeekPlan ==
    /\ phase = "EVAL_WEEK"
    /\ week < MaxWeeks
    /\ LET next_w == week + 1
       IN \E req_mode \in Modes,
             reg \in (IF next_w = 1 THEN (Regimes \ {"DRIFT_UNDER_3PCT"})
                      ELSE IF MonthOf(next_w) /= MonthOf(week) THEN Regimes
                      ELSE {"CASH_TRAP_HK"}) :
          LET p_st == ResolvePrevAllocState(next_w, has_prev_plan, req_mode, prev_plan_alloc, disk_alloc)
              a_res == RunMonthlyAllocator(next_w, req_mode, p_st, disk_alloc.prior, reg)
              new_disk == PersistDiskAllocV2(next_w, a_res.updated, disk_alloc, disk_hist_last)
              leaked == (p_st.valid /\ p_st.mode /= req_mode)
          IN /\ week'                = next_w
             /\ phase'               = "AFTER_EVAL"
             /\ active_mode'         = req_mode
             /\ max_hist_used'       = next_w
             /\ disk_hist_last'      = Max2(disk_hist_last, next_w)
             /\ week_regs'           = [week_regs EXCEPT ![next_w] = reg]
             /\ alloc_w'             = a_res.w
             /\ alloc_shy'           = a_res.shy
             /\ alloc_action'        = a_res.action
             /\ alloc_eval_month'    = a_res.updated.eval_month
             /\ alloc_eval_asof'     = a_res.updated.eval_asof
             /\ last_used_cov'       = a_res.used_cov
             /\ last_raw_vols'       = a_res.raw_v
             /\ last_slacks'         = a_res.slacks
             /\ last_inv_fracs'      = a_res.inv_f
             /\ last_act_vols'       = a_res.act_v
             /\ last_w_raw_hrp'      = a_res.w_raw_hrp
             /\ last_w_act_hrp'      = a_res.w_act_hrp
             /\ last_corr_kept'      = a_res.corr_kept
             /\ disk_alloc'          = new_disk
             /\ first_run_w'         = a_res.w
             /\ first_run_shy'       = a_res.shy
             /\ first_run_action'    = a_res.action
             /\ first_run_mode'      = a_res.updated.mode
             /\ rerun_count'         = 0
             /\ switch_count'        = 0
             /\ backfill_count'      = 0
             /\ mode_leak_witness'   = (mode_leak_witness \/ leaked)
             /\ UNCHANGED <<has_prev_plan, prev_plan_alloc,
                            rerun_w_mismatch, rerun_act_mismatch, rerun_mode_mismatch,
                            backfill_clobbered, backfill_pit_bad>>

RerunSameDay ==
    /\ phase = "AFTER_EVAL"
    /\ rerun_count < MaxSameDayReruns
    /\ LET reg      == week_regs[week]
           p_st     == ResolvePrevAllocState(week, has_prev_plan, active_mode, prev_plan_alloc, disk_alloc)
           a_res    == RunMonthlyAllocator(week, active_mode, p_st, disk_alloc.prior, reg)
           new_disk == PersistDiskAllocV2(week, a_res.updated, disk_alloc, disk_hist_last)
           w_diff   == (a_res.w /= first_run_w \/ a_res.shy /= first_run_shy)
           act_diff == (a_res.action /= first_run_action)
           mod_diff == (a_res.updated.mode /= first_run_mode)
           leaked   == (p_st.valid /\ p_st.mode /= active_mode)
       IN /\ alloc_w'             = a_res.w
          /\ alloc_shy'           = a_res.shy
          /\ alloc_action'        = a_res.action
          /\ alloc_eval_month'    = a_res.updated.eval_month
          /\ alloc_eval_asof'     = a_res.updated.eval_asof
          /\ last_used_cov'       = a_res.used_cov
          /\ last_raw_vols'       = a_res.raw_v
          /\ last_slacks'         = a_res.slacks
          /\ last_inv_fracs'      = a_res.inv_f
          /\ last_act_vols'       = a_res.act_v
          /\ last_w_raw_hrp'      = a_res.w_raw_hrp
          /\ last_w_act_hrp'      = a_res.w_act_hrp
          /\ last_corr_kept'      = a_res.corr_kept
          /\ disk_alloc'          = new_disk
          /\ rerun_count'         = rerun_count + 1
          /\ rerun_w_mismatch'    = (rerun_w_mismatch \/ w_diff)
          /\ rerun_act_mismatch'  = (rerun_act_mismatch \/ act_diff)
          /\ rerun_mode_mismatch' = (rerun_mode_mismatch \/ mod_diff)
          /\ mode_leak_witness'   = (mode_leak_witness \/ leaked)
          /\ UNCHANGED <<week, phase, has_prev_plan, active_mode, max_hist_used, disk_hist_last, week_regs,
                         prev_plan_alloc, first_run_w, first_run_shy, first_run_action, first_run_mode,
                         switch_count, backfill_count, backfill_clobbered, backfill_pit_bad>>

SwitchModeSameDay ==
    /\ phase = "AFTER_EVAL"
    /\ switch_count < MaxSameDaySwitches
    /\ \E new_mode \in (Modes \ {active_mode}) :
       LET reg      == week_regs[week]
           p_st     == ResolvePrevAllocState(week, has_prev_plan, new_mode, prev_plan_alloc, disk_alloc)
           a_res    == RunMonthlyAllocator(week, new_mode, p_st, disk_alloc.prior, reg)
           new_disk == PersistDiskAllocV2(week, a_res.updated, disk_alloc, disk_hist_last)
           leaked   == (p_st.valid /\ p_st.mode /= new_mode)
       IN /\ active_mode'       = new_mode
          /\ alloc_w'           = a_res.w
          /\ alloc_shy'         = a_res.shy
          /\ alloc_action'      = a_res.action
          /\ alloc_eval_month'  = a_res.updated.eval_month
          /\ alloc_eval_asof'   = a_res.updated.eval_asof
          /\ last_used_cov'     = a_res.used_cov
          /\ last_raw_vols'     = a_res.raw_v
          /\ last_slacks'       = a_res.slacks
          /\ last_inv_fracs'    = a_res.inv_f
          /\ last_act_vols'     = a_res.act_v
          /\ last_w_raw_hrp'    = a_res.w_raw_hrp
          /\ last_w_act_hrp'    = a_res.w_act_hrp
          /\ last_corr_kept'    = a_res.corr_kept
          /\ disk_alloc'        = new_disk
          /\ first_run_w'       = a_res.w
          /\ first_run_shy'     = a_res.shy
          /\ first_run_action'  = a_res.action
          /\ first_run_mode'    = a_res.updated.mode
          /\ switch_count'      = switch_count + 1
          /\ rerun_count'       = 0
          /\ mode_leak_witness' = (mode_leak_witness \/ leaked)
          /\ UNCHANGED <<week, phase, has_prev_plan, max_hist_used, disk_hist_last, week_regs,
                         prev_plan_alloc, backfill_count,
                         rerun_w_mismatch, rerun_act_mismatch, rerun_mode_mismatch,
                         backfill_clobbered, backfill_pit_bad>>

HistoricalBackfill ==
    \* Out-of-order historical --asof < week invocation against live state_dir (Fix L1-A guard)
    /\ phase = "AFTER_EVAL"
    /\ week >= 2
    /\ backfill_count < MaxBackfills
    /\ \E bf_w \in 1..(week - 1), bf_mode \in Modes :
       LET bf_reg   == week_regs[bf_w]
           p_st     == ResolvePrevAllocState(bf_w, FALSE, bf_mode, NullShallow, disk_alloc)
           a_res    == RunMonthlyAllocator(bf_w, bf_mode, p_st, disk_alloc.prior, bf_reg)
           new_disk == PersistDiskAllocV2(bf_w, a_res.updated, disk_alloc, disk_hist_last)
           clobber  == (new_disk /= disk_alloc)
       IN /\ disk_alloc'         = new_disk
          /\ backfill_count'     = backfill_count + 1
          /\ backfill_clobbered' = (backfill_clobbered \/ clobber)
          /\ backfill_pit_bad'   = (backfill_pit_bad \/ (bf_w > week))
          /\ UNCHANGED <<week, phase, has_prev_plan, active_mode, max_hist_used, disk_hist_last, week_regs,
                         alloc_w, alloc_shy, alloc_action, alloc_eval_month, alloc_eval_asof,
                         last_used_cov, last_raw_vols, last_slacks, last_inv_fracs,
                         last_act_vols, last_w_raw_hrp, last_w_act_hrp, last_corr_kept,
                         prev_plan_alloc, first_run_w, first_run_shy, first_run_action, first_run_mode,
                         rerun_count, switch_count,
                         rerun_w_mismatch, rerun_act_mismatch, rerun_mode_mismatch, mode_leak_witness>>

CommitAndContinue ==
    /\ phase = "AFTER_EVAL"
    /\ prev_plan_alloc' = IF has_prev_plan
                          THEN [valid |-> TRUE, mode |-> active_mode, w |-> alloc_w, shy |-> alloc_shy,
                                eval_month |-> alloc_eval_month, eval_asof |-> alloc_eval_asof]
                          ELSE prev_plan_alloc
    /\ phase'           = IF week < MaxWeeks THEN "EVAL_WEEK" ELSE "DONE"
    /\ UNCHANGED <<week, has_prev_plan, active_mode, max_hist_used, disk_hist_last, week_regs,
                   alloc_w, alloc_shy, alloc_action, alloc_eval_month, alloc_eval_asof,
                   last_used_cov, last_raw_vols, last_slacks, last_inv_fracs,
                   last_act_vols, last_w_raw_hrp, last_w_act_hrp, last_corr_kept,
                   disk_alloc, first_run_w, first_run_shy, first_run_action, first_run_mode,
                   rerun_count, switch_count, backfill_count,
                   rerun_w_mismatch, rerun_act_mismatch, rerun_mode_mismatch,
                   mode_leak_witness, backfill_clobbered, backfill_pit_bad>>

Terminate ==
    /\ phase = "DONE"
    /\ UNCHANGED vars

Next ==
    \/ EvalWeekPlan
    \/ RerunSameDay
    \/ SwitchModeSameDay
    \/ HistoricalBackfill
    \/ CommitAndContinue
    \/ Terminate

Spec == Init /\ [][Next]_vars

VecInRange(v, lo, hi) == \A k \in SleeveNames : v[k] \in lo..hi

TypeOK ==
    /\ week \in 0..MaxWeeks
    /\ phase \in {"EVAL_WEEK", "AFTER_EVAL", "DONE"}
    /\ has_prev_plan \in HasPrevPlanModes
    /\ active_mode \in (Modes \cup {"NONE"})
    /\ max_hist_used \in 0..MaxWeeks
    /\ disk_hist_last \in 0..MaxWeeks
    /\ VecInRange(alloc_w, 0, 1000)
    /\ alloc_shy \in 0..1000
    /\ alloc_action \in {"NONE", "INITIALIZED", "REBALANCED", "RETAINED_DRIFT_BAND", "RETAINED_INTRA_MONTH"}
    /\ alloc_eval_month \in 0..2
    /\ alloc_eval_asof \in 0..MaxWeeks
    /\ last_used_cov \in BOOLEAN
    /\ last_corr_kept \in BOOLEAN
    /\ rerun_count \in 0..MaxSameDayReruns
    /\ switch_count \in 0..MaxSameDaySwitches
    /\ backfill_count \in 0..MaxBackfills
    /\ rerun_w_mismatch \in BOOLEAN
    /\ rerun_act_mismatch \in BOOLEAN
    /\ rerun_mode_mismatch \in BOOLEAN
    /\ mode_leak_witness \in BOOLEAN
    /\ backfill_clobbered \in BOOLEAN
    /\ backfill_pit_bad \in BOOLEAN

ZeroLeverageAndStrictBounds ==
    week > 0 =>
        LET us_b == alloc_w.us_macro + alloc_w.us_sqm + alloc_shy
            hk_b == alloc_w.hk_etf + alloc_w.hk_bluechip
        IN /\ us_b + hk_b = 1000
           /\ alloc_shy >= 0
           /\ IF active_mode \in {"active_risk_hrp", "minvar_lw"}
              THEN \A k \in SleeveNames : alloc_w[k] >= 50 /\ alloc_w[k] <= 600
              ELSE IF alloc_shy > 0
                   THEN \A k \in SleeveNames : alloc_w[k] >= 32 /\ alloc_w[k] <= 600
                   ELSE \A k \in SleeveNames : alloc_w[k] >= 50 /\ alloc_w[k] <= 600

ActiveRiskNoRattrayOverflow ==
    (week > 0 /\ active_mode \in {"active_risk_hrp", "minvar_lw"}) =>
        alloc_shy = 0

ActiveRiskMathAndDeCashTrap ==
    (week > 0 /\ active_mode = "active_risk_hrp" /\ last_used_cov) =>
        /\ ActiveVolFloor > 0 /\ ActiveVolFloor <= 1000
        /\ last_corr_kept
        /\ \A k \in SleeveNames :
              /\ last_inv_fracs[k] >= ActiveVolFloor
              /\ last_inv_fracs[k] > 0
              /\ last_act_vols[k] >= last_raw_vols[k]
              /\ (last_slacks[k] > 0 => last_act_vols[k] > last_raw_vols[k])
        /\ (week_regs[week] = "CASH_TRAP_HK" =>
              last_w_act_hrp.hk_etf < last_w_raw_hrp.hk_etf)

ModePreservationAndPriorBound ==
    /\ ~mode_leak_witness
    /\ (week > 0 /\ disk_alloc.valid => disk_alloc.mode = active_mode)
    /\ (disk_alloc.valid /\ disk_alloc.prior.valid =>
          /\ disk_alloc.prior.eval_asof < disk_alloc.eval_asof
          /\ disk_alloc.prior.mode = disk_alloc.mode)

SameDayIdempotency ==
    /\ ~rerun_w_mismatch
    /\ ~rerun_act_mismatch
    /\ ~rerun_mode_mismatch

PitCausalityAndBackfillSafety ==
    /\ max_hist_used <= week
    /\ ~backfill_pit_bad
    /\ ~backfill_clobbered

=============================================================================
