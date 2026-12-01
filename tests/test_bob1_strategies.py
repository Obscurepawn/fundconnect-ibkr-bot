"""BoB #1 parity, unit-invariant, composite integration, and backward-compatibility test suite."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from fundconnect_bot.cli import _format_plan_markdown
from fundconnect_bot.cli import main as cli_main
from fundconnect_bot.config import (
    HK_DEFENSIVE_SYMBOL,
    US_DEFENSIVE_SYMBOL,
    SleeveCadences,
    SleeveWeights,
)
from fundconnect_bot.data.calendars import latest_completed_session, next_market_session
from fundconnect_bot.data.cryptoracle import load_or_fetch_cryptoracle_btc
from fundconnect_bot.data.indexone import load_hk_eod_from_cache, load_us_dataset_from_cache
from fundconnect_bot.data.tushare import load_hk_tushare_from_cache
from fundconnect_bot.execution.policy import _plan_market_budget_weights
from fundconnect_bot.strategies.composite import (
    BOB1_ALLOCATOR_DIAG_KEY,
    BOB1_RATTRAY_OVERFLOW_KEY,
    LiveSleeveState,
    _resolve_prev_allocation_state,
    build_weekly_plan,
    load_weekly_plan,
    save_weekly_plan,
)
from fundconnect_bot.strategies.hk_bluechip import (
    compute_hk_bluechip_v2_targets,
    solve_boyd_l1_ntz,
)
from fundconnect_bot.strategies.hk_etf import (
    HK_CORE_CLUSTER,
    _compute_hk_etf_v2_from_features,
    compute_hk_etf_v2_targets,
)
from fundconnect_bot.strategies.portfolio_alloc import (
    SLEEVE_KEYS,
    AllocationState,
    SleeveDayRecord,
    SleeveHistoryStore,
    active_risk_hrp,
    apply_excess_slack_recycling,
    apply_rattray_negative_trend_damp,
    bootstrap_sleeve_history_from_cache,
    build_active_risk_lw_cov,
    build_annualized_lw_cov,
    compute_bob1_monthly_allocation,
    load_allocation_state,
    parse_allocator_mode,
    project_bounded_simplex,
    save_allocation_state,
    solve_hrp,
    solve_minvar_lw,
)
from fundconnect_bot.strategies.us_macro import (
    _apply_staggered_2w_tranches,
    compute_us_macro_v4_targets,
)
from fundconnect_bot.strategies.us_quality_mom import compute_us_sqm_v2_targets

REPO_ROOT = Path(__file__).resolve().parents[1]
TM_US_CACHE_DIR = Path("/home/obscure/TradeMaster/data/fundconnect_us")
TM_HK_CACHE_DIR = Path("/home/obscure/TradeMaster/data/fundconnect_hk")
HAS_TM_US_CACHE = (TM_US_CACHE_DIR / "indexone").exists() or (
    TM_US_CACHE_DIR / "us_eod.parquet"
).exists()
HAS_TM_HK_CACHE = (TM_HK_CACHE_DIR / "tushare").exists()
HAS_TM_BOTH_CACHE = HAS_TM_US_CACHE and HAS_TM_HK_CACHE


# ---------------------------------------------------------------------------
# 1. Exact Numerical Parity Tests Against Frozen TradeMaster Cache (2026-11-13)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not HAS_TM_US_CACHE, reason="Frozen TradeMaster US cache not present")
def test_bob1_us_macro_v4_and_us_sqm_v2_exact_parity_20261113() -> None:
    asof = date(2026, 11, 13)
    us_data = load_us_dataset_from_cache(TM_US_CACHE_DIR, max_date=asof)
    crypto_rows, _ = load_or_fetch_cryptoracle_btc(TM_US_CACHE_DIR, end_date=asof, refresh=False)

    # 1a. US Macro All-Weather v4 cold-start exact 8-decimal parity
    w_mac, diag_mac = compute_us_macro_v4_targets(asof, us_data.eod_by_symbol, crypto_rows)
    assert w_mac == {
        "IEF.US": Decimal("0.05404593"),
        "SCHD.US": Decimal("0.24261245"),
        "SHY.US": Decimal("0.67834160"),
    }
    assert sum(w_mac.values(), Decimal(0)) <= Decimal("0.97500000")
    assert diag_mac["strategy"] == "us_macro_v4_rp_sbc"
    assert diag_mac["tranche_cold_start"] is True
    assert diag_mac["tranche_state"]["step"] == 1
    assert diag_mac["sbc_corr"] == pytest.approx(0.1216, abs=1e-4)
    assert diag_mac["canary_brake"] == pytest.approx(0.9289, abs=1e-4)
    assert diag_mac["avg_breadth"] == pytest.approx(0.2016, abs=1e-4)

    # 1b. US Macro v4 stateful Stag2W K=2 progression (2026-11-06 -> 2026-11-13)
    w_mac_prev, diag_mac_prev = compute_us_macro_v4_targets(
        date(2026, 11, 6), us_data.eod_by_symbol, crypto_rows
    )
    assert w_mac_prev and diag_mac_prev["tranche_state"]["step"] == 1
    w_mac_next, diag_mac_next = compute_us_macro_v4_targets(
        asof,
        us_data.eod_by_symbol,
        crypto_rows,
        tranche_state=diag_mac_prev["tranche_state"],
    )
    assert diag_mac_next["tranche_cold_start"] is False
    assert diag_mac_next["tranche_updated_slot"] == 1
    assert diag_mac_next["tranche_state"]["step"] == 2
    assert sum(w_mac_next.values(), Decimal(0)) <= Decimal("0.97500000")

    # 1c. US Sector Quality Momentum v2 cold-start exact 8-decimal parity
    w_sqm, diag_sqm = compute_us_sqm_v2_targets(
        asof, us_data.eod_by_symbol, us_data.fundamentals_rows
    )
    expected_sqm = {
        "AAPL.US": Decimal("0.09846349"),
        "ABBV.US": Decimal("0.10919525"),
        "CVX.US": Decimal("0.09152775"),
        "JNJ.US": Decimal("0.08927209"),
        "KO.US": Decimal("0.12000000"),
        "MA.US": Decimal("0.09668839"),
        "MSFT.US": Decimal("0.07911760"),
        "PG.US": Decimal("0.10412592"),
        "SHY.US": Decimal("0.00551322"),
        "V.US": Decimal("0.09941681"),
        "XOM.US": Decimal("0.08167942"),
    }
    assert w_sqm == expected_sqm
    assert diag_sqm["pit_eligible_count"] == 42
    assert diag_sqm["breadth_100"] == pytest.approx(0.7292, abs=1e-4)
    assert diag_sqm["risk_scale"] == pytest.approx(1.0, abs=1e-6)
    assert all(cnt <= 2 for cnt in diag_sqm["sectors"].values())
    assert all(
        w <= Decimal("0.12000000") for sym, w in w_sqm.items() if sym != US_DEFENSIVE_SYMBOL
    )


@pytest.mark.skipif(not HAS_TM_HK_CACHE, reason="Frozen TradeMaster HK cache not present")
def test_bob1_hk_etf_v2_and_hk_bluechip_v2_exact_parity_20261113() -> None:
    asof = date(2026, 11, 13)
    hk_ts = load_hk_tushare_from_cache(TM_HK_CACHE_DIR, max_date=asof)
    hk_open_set = frozenset(hk_ts.open_dates)
    hk_asof = latest_completed_session("HK", asof, hk_open_dates=hk_open_set)
    hk_sessions = tuple(d for d in hk_ts.open_dates if date(2023, 6, 1) <= d <= hk_asof)
    hk_bars, _ = load_hk_eod_from_cache(TM_HK_CACHE_DIR, hk_sessions=hk_sessions, max_date=hk_asof)
    after_hk = [d for d in hk_ts.open_dates if d > hk_asof]
    hk_next = after_hk[0] if after_hk else next_market_session("HK", hk_asof)

    # 2a. HK ETF v2 cold-start exact Fixed8 parity
    w_etf, diag_etf = compute_hk_etf_v2_targets(
        hk_asof, hk_sessions, hk_next, hk_bars, hk_ts.hk_hold_rows, hk_ts.ggt_rows
    )
    assert w_etf == {HK_DEFENSIVE_SYMBOL: Decimal("0.92000000")}
    assert diag_etf["sb_trend_z"] == pytest.approx(-1.3248, abs=1e-4)
    assert diag_etf["cold_start"] is True

    # 2b. HK Bluechip v2 cold-start exact Fixed8 parity
    w_bc, diag_bc = compute_hk_bluechip_v2_targets(
        hk_asof, hk_sessions, hk_next, hk_bars, hk_ts.hk_hold_rows, hk_ts.ggt_rows
    )
    assert w_bc == {
        "0002.HK": Decimal("0.12841621"),
        "0669.HK": Decimal("0.09022758"),
        "3988.HK": Decimal("0.08511662"),
    }
    assert diag_bc["gross_budget"] == pytest.approx(0.3038, abs=1e-4)
    assert diag_bc["regime_mult"] == pytest.approx(0.35, abs=1e-4)
    assert all(w <= Decimal("0.14000000") for w in w_bc.values())


@pytest.mark.skipif(not HAS_TM_BOTH_CACHE, reason="Frozen TradeMaster US/HK caches not present")
def test_bob1_hrp_strategic_allocator_and_weekly_plan_parity_20261113(tmp_path: Path) -> None:
    asof = date(2026, 11, 13)
    store = bootstrap_sleeve_history_from_cache(
        asof,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        history_sessions=160,
    )
    assert len(store.slice_up_to(asof)) >= 127

    dec_hrp = compute_bob1_monthly_allocation(asof, store, mode="hrp_strategic")
    assert dec_hrp.diagnostics["action"] == "INITIALIZED"
    assert sum(dec_hrp.sleeve_weights.values(), Decimal(0)) + dec_hrp.shy_overflow_weight == Decimal(
        "1.00000000"
    )
    for k in SLEEVE_KEYS:
        assert Decimal("0.05000000") <= dec_hrp.sleeve_weights[k] <= Decimal("0.60000000")

    dec_mv = compute_bob1_monthly_allocation(asof, store, mode="minvar_lw")
    assert sum(dec_mv.sleeve_weights.values(), Decimal(0)) == Decimal("1.00000000")
    for k in SLEEVE_KEYS:
        assert Decimal("0.05000000") <= dec_mv.sleeve_weights[k] <= Decimal("0.60000000")

    # Full end-to-end build_weekly_plan(..., strategy_profile="bob1") with isolated state_dir
    state_dir = tmp_path / "state"
    plan = build_weekly_plan(
        asof_date=asof,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="hrp_strategic",
        state_dir=state_dir,
    )
    assert plan.summary["strategy_profile"] == "bob1"
    assert plan.summary["allocator_mode"] == "hrp_strategic"
    assert BOB1_ALLOCATOR_DIAG_KEY in plan.sleeve_diagnostics
    assert (state_dir / "bob1_sleeve_history.json").exists()
    assert (state_dir / "bob1_allocation_state.json").exists()

    # Exact match against persisted canonical history store (and <= 5e-8 vs unrounded in-memory store)
    persisted_store = SleeveHistoryStore.load(state_dir / "bob1_sleeve_history.json")
    dec_persisted = compute_bob1_monthly_allocation(asof, persisted_store, mode="hrp_strategic")
    assert Decimal(plan.sleeve_weights["us_macro_allweather_v4"]) == dec_persisted.sleeve_weights["us_macro"]
    assert Decimal(plan.sleeve_weights["us_sector_quality_mom_v2"]) == dec_persisted.sleeve_weights["us_sqm"]
    assert Decimal(plan.sleeve_weights["hk_etf_southbound_rot_v2"]) == dec_persisted.sleeve_weights["hk_etf"]
    assert (
        Decimal(plan.sleeve_weights["hk_southbound_bluechip_v2"])
        == dec_persisted.sleeve_weights["hk_bluechip"]
    )
    for plan_key, alloc_key in (
        ("us_macro_allweather_v4", "us_macro"),
        ("us_sector_quality_mom_v2", "us_sqm"),
        ("hk_etf_southbound_rot_v2", "hk_etf"),
        ("hk_southbound_bluechip_v2", "hk_bluechip"),
    ):
        assert abs(Decimal(plan.sleeve_weights[plan_key]) - dec_hrp.sleeve_weights[alloc_key]) <= Decimal(
            "0.00000005"
        )
    us_b, hk_b = _plan_market_budget_weights(plan)
    assert us_b + hk_b == pytest.approx(1.0)
    assert us_b == pytest.approx(
        float(
            dec_persisted.sleeve_weights["us_macro"]
            + dec_persisted.sleeve_weights["us_sqm"]
            + dec_persisted.shy_overflow_weight
        )
    )

    # Save & reload SHA-256 verification
    saved = save_weekly_plan(plan, tmp_path / "plan_bob1_20261113.json")
    reloaded = load_weekly_plan(saved)
    assert reloaded.plan_sha256 == plan.plan_sha256

    # Markdown report renders dynamic BoB #1 weights & allocator status (no hardcoded 35%/35%/20%/10%)
    md = _format_plan_markdown(plan)
    assert "`bob1`" in md
    assert "hrp_strategic" in md
    assert "us_macro_allweather_v4" in md
    assert "last_eval_month=2026-11" in md
    assert "35% us_macro_allweather_v1" not in md


# ---------------------------------------------------------------------------
# 2. Core Unit Invariants Across All 4 Sleeves & HRP-Strategic Allocator
# ---------------------------------------------------------------------------
def test_us_macro_v4_staggered_2w_k2_tranche_alternation_and_zero_leverage_cap() -> None:
    w0_raw = {"SPY.US": 0.60, "GLD.US": 0.30, "SHY.US": 0.075}
    blended0, st0, cold0, slot0 = _apply_staggered_2w_tranches(w0_raw, None, staggered_2w=True)
    assert cold0 is True
    assert slot0 == 0
    assert st0 is not None
    assert st0["step"] == 1
    # Cold start fills BOTH slots identically so week 0 has zero cash drag
    assert blended0 == pytest.approx(w0_raw)
    assert st0["tranches"][0] == w0_raw and st0["tranches"][1] == w0_raw

    # Week 1: updates slot 1 (step=1 -> 1 % 2 == 1), blends 50/50 with slot 0
    w1_raw = {"QQQ.US": 0.40, "IEF.US": 0.40, "SHY.US": 0.175}
    blended1, st1, cold1, slot1 = _apply_staggered_2w_tranches(w1_raw, st0, staggered_2w=True)
    assert cold1 is False
    assert slot1 == 1
    assert st1 is not None
    assert st1["step"] == 2
    assert blended1["SPY.US"] == pytest.approx(0.30)
    assert blended1["QQQ.US"] == pytest.approx(0.20)
    assert blended1["SHY.US"] == pytest.approx(0.125)
    assert sum(blended1.values()) <= 0.975 + 1e-12

    # Week 2: updates slot 0 (step=2 -> 2 % 2 == 0), retaining Week 1 in slot 1
    w2_raw = {"SHY.US": 0.975}
    blended2, st2, cold2, slot2 = _apply_staggered_2w_tranches(w2_raw, st1, staggered_2w=True)
    assert cold2 is False
    assert slot2 == 0
    assert st2 is not None
    assert st2["step"] == 3
    assert blended2.get("SPY.US", 0.0) == pytest.approx(0.0)
    assert blended2["QQQ.US"] == pytest.approx(0.20)
    assert blended2["SHY.US"] == pytest.approx(0.575)
    assert sum(blended2.values()) <= 0.975 + 1e-12


@pytest.mark.skipif(not HAS_TM_US_CACHE, reason="Frozen TradeMaster US cache not present")
def test_us_sqm_v2_rank_hysteresis_and_2p5_pct_drift_lock() -> None:
    asof = date(2026, 11, 13)
    us_data = load_us_dataset_from_cache(TM_US_CACHE_DIR, max_date=asof)

    # Cold start picks top-10 (enter <= 10, sector_cap <= 2, single_name_cap <= 0.12)
    w_cold, diag_cold = compute_us_sqm_v2_targets(
        asof, us_data.eod_by_symbol, us_data.fundamentals_rows
    )
    cold_selected = set(diag_cold["selected"])
    assert len(cold_selected) == 10

    # Drift lock: if actual_sleeve_weights drifted +/-1.0% (<= 2.5% band) -> locks onto actual weights!
    actual_within_band = {k: float(v) for k, v in w_cold.items()}
    actual_within_band["AAPL.US"] += 0.01
    actual_within_band["MSFT.US"] -= 0.01
    w_locked, diag_locked = compute_us_sqm_v2_targets(
        asof,
        us_data.eod_by_symbol,
        us_data.fundamentals_rows,
        held_stocks=frozenset(cold_selected),
        actual_sleeve_weights=actual_within_band,
    )
    assert diag_locked["skipped_rebalance"] is True
    assert diag_locked["retained_via_drift_band"] is True
    assert set(w_locked) == set(w_cold)
    assert float(w_locked["AAPL.US"]) == pytest.approx(actual_within_band["AAPL.US"], abs=2e-6)
    assert float(w_locked["MSFT.US"]) == pytest.approx(actual_within_band["MSFT.US"], abs=2e-6)
    assert sum(w_locked.values(), Decimal(0)) <= Decimal("0.97500000")

    # Rank hysteresis (hold <= 16): holding PM.US in place of sector peer PG.US retains PM.US!
    w_hyst, diag_hyst = compute_us_sqm_v2_targets(
        asof,
        us_data.eod_by_symbol,
        us_data.fundamentals_rows,
        held_stocks=frozenset((cold_selected - {"PG.US"}) | {"PM.US"}),
    )
    assert "PM.US" in diag_hyst["selected"]
    assert len(diag_hyst["selected"]) == 10
    assert all(cnt <= 2 for cnt in diag_hyst["sectors"].values())
    assert sum(w_hyst.values(), Decimal(0)) <= Decimal("0.97500000")
    assert all(w <= Decimal("0.12000000") for s, w in w_hyst.items() if s != US_DEFENSIVE_SYMBOL)

    # Sector cap (<= 2): holding KO.US + PG.US + PM.US (3 consumer staples) blocks a 3rd staple!
    _, diag_cap = compute_us_sqm_v2_targets(
        asof,
        us_data.eod_by_symbol,
        us_data.fundamentals_rows,
        held_stocks=frozenset(cold_selected | {"PM.US"}),
    )
    assert diag_cap["sectors"].get("consumer_staples", 0) <= 2
    assert "PM.US" not in diag_cap["selected"]


def test_hk_etf_v2_three_cluster_deduplication_and_instant_shock_exit() -> None:
    asof = date(2026, 11, 13)
    syms = ("2800.HK", "2828.HK", "3033.HK", "2823.HK", "3081.HK")

    # Case A: All 3 HK core ETFs (2800/2828/3033) rank #1/#2/#3 -> cluster dedup allows AT MOST 1!
    r5 = {"2800.HK": 0.02, "2828.HK": 0.02, "3033.HK": 0.03, "2823.HK": 0.01, "3081.HK": 0.01}
    r20 = {"2800.HK": 0.12, "2828.HK": 0.11, "3033.HK": 0.15, "2823.HK": 0.06, "3081.HK": 0.05}
    r60 = {"2800.HK": 0.18, "2828.HK": 0.17, "3033.HK": 0.22, "2823.HK": 0.09, "3081.HK": 0.08}
    r120 = {"2800.HK": 0.20, "2828.HK": 0.19, "3033.HK": 0.25, "2823.HK": 0.10, "3081.HK": 0.10}
    sma20 = dict.fromkeys(syms, 0.04)
    sma60 = dict.fromkeys(syms, 0.06)
    vol10 = dict.fromkeys(syms, 0.16)
    vol20 = dict.fromkeys(syms, 0.16)
    vol60 = dict.fromkeys(syms, 0.16)

    w_dedup, diag_dedup = _compute_hk_etf_v2_from_features(
        asof,
        sb_trend_z=0.5,
        sb_z60=0.4,
        r5=r5,
        r20=r20,
        r60=r60,
        r120=r120,
        sma20=sma20,
        sma60=sma60,
        vol10=vol10,
        vol20=vol20,
        vol60=vol60,
        is_cold_start=True,
    )
    selected_core = set(diag_dedup["selected"]) & HK_CORE_CLUSTER
    assert len(selected_core) == 1
    assert selected_core == {"3033.HK"}
    assert set(diag_dedup["selected"]) == {"3033.HK", "2823.HK", "3081.HK"}
    assert sum(w_dedup.values(), Decimal(0)) <= Decimal("0.94000000")

    # Case B: Instant shock exit bypasses partial_lam=0.55 blending on a held ETF experiencing own_shock!
    r5_shock = {**r5, "3081.HK": -0.060}
    vol10_shock = {**vol10, "3081.HK": 0.30}  # 0.30 / 0.16 = 1.875 > 1.50 & r5 = -6.0% < -4.0%
    w_shock, diag_shock = _compute_hk_etf_v2_from_features(
        asof,
        sb_trend_z=0.5,
        sb_z60=0.4,
        r5=r5_shock,
        r20=r20,
        r60=r60,
        r120=r120,
        sma20=sma20,
        sma60=sma60,
        vol10=vol10_shock,
        vol20=vol20,
        vol60=vol60,
        actual_sleeve_weights={"3081.HK": 0.35, "2823.HK": 0.30, "3053.HK": 0.25},
        is_cold_start=False,
        fast_shock_exit=True,
    )
    assert "3081.HK" in diag_shock["shocked"]
    assert "3081.HK" not in w_shock  # Instant exit to 0.0 (not 0.45 * 0.35 = 0.1575!)


def test_hk_bluechip_v2_boyd_l1_ntz_deadband_and_single_name_cap() -> None:
    alphas = {"0002.HK": 1.2, "0003.HK": 0.9, "0700.HK": 3.0, "0939.HK": -0.5}
    variances = {"0002.HK": 0.04, "0003.HK": 0.04, "0700.HK": 0.09, "0939.HK": 0.04}
    cur_w = {"0002.HK": 0.10, "0003.HK": 0.08}

    # Strong alpha on 0700.HK must still obey max_single_weight <= 0.14 and gross_budget <= 0.35
    sol = solve_boyd_l1_ntz(
        alphas,
        variances,
        cur_w,
        gross_budget=0.35,
        max_single_weight=0.14,
        gamma=40.0,
        kappa=0.50,
    )
    assert all(0.0 <= w <= 0.14 + 1e-9 for w in sol.values())
    assert sum(sol.values()) <= 0.35 + 1e-9
    assert sol["0700.HK"] == pytest.approx(0.14, abs=1e-6)

    # Small alpha perturbation inside L1 no-trade zone (|alpha - gamma*var*w_cur| <= kappa) holds exact w_cur
    # For w_cur=0.10, gamma=40, var=0.04 -> gamma*var*w_cur = 0.16; with kappa=0.50 and nu=0,
    # any alpha in [-0.34, +0.66] keeps w pinned at 0.10!
    sol_ntz = solve_boyd_l1_ntz(
        {"0002.HK": 0.20, "0003.HK": 0.15},
        {"0002.HK": 0.04, "0003.HK": 0.04},
        {"0002.HK": 0.10, "0003.HK": 0.08},
        gross_budget=0.50,
        max_single_weight=0.14,
        gamma=40.0,
        kappa=0.50,
    )
    assert sol_ntz["0002.HK"] == pytest.approx(0.10, abs=1e-9)
    assert sol_ntz["0003.HK"] == pytest.approx(0.08, abs=1e-9)


def test_hrp_strategic_bounds_slack_recycling_rattray_overflow_and_drift_band() -> None:
    # 1. Strict [0.05, 0.60] box bounds even under extreme 100x variance disparity
    cov_extreme = np.diag([0.0025, 0.04, 0.25, 0.36])
    w_hrp = solve_hrp(cov_extreme, min_w=0.05, max_w=0.60)
    w_mv = solve_minvar_lw(cov_extreme, min_w=0.05, max_w=0.60)
    for w in (w_hrp, w_mv):
        assert float(np.sum(w)) == pytest.approx(1.0, abs=1e-9)
        assert bool(np.all(w >= 0.05 - 1e-9))
        assert bool(np.all(w <= 0.60 + 1e-9))

    proj = project_bounded_simplex(np.array([0.95, 0.02, 0.02, 0.01]), min_w=0.05, max_w=0.60)
    assert float(np.sum(proj)) == pytest.approx(1.0, abs=1e-9)
    assert proj[0] == pytest.approx(0.60, abs=1e-9)
    assert bool(np.all(proj >= 0.05 - 1e-9))

    # 2. Excess-slack recycling guard: ALL sleeves > 0.45 slack -> ZERO recycling (no re-leveraging!)
    base_w = np.array([0.30, 0.30, 0.20, 0.20])
    all_high_slack = np.array([0.65, 0.70, 0.80, 0.90])
    unchanged = apply_excess_slack_recycling(base_w, all_high_slack, thresh=0.45, strength=0.50)
    assert np.allclose(unchanged, base_w, atol=1e-12)

    # Partial high slack: idle weight recycled strictly to active sleeves (slack <= 0.45)
    partial_slack = np.array([0.85, 0.10, 0.90, 0.20])
    recycled = apply_excess_slack_recycling(base_w, partial_slack, thresh=0.45, strength=0.50)
    assert float(np.sum(recycled)) == pytest.approx(1.0, abs=1e-9)
    assert recycled[0] < base_w[0] and recycled[2] < base_w[2]
    assert recycled[1] > base_w[1] and recycled[3] > base_w[3]
    assert bool(np.all(recycled >= 0.05 - 1e-9)) and bool(np.all(recycled <= 0.60 + 1e-9))

    # 3. Rattray negative-trend damping:
    # 3a. Mixed signs -> renormalize, shy_overflow == 0.0
    w_mixed, shy_mixed = apply_rattray_negative_trend_damp(
        base_w, np.array([0.10, -0.10, 0.05, -0.05]), max_damp=0.35
    )
    assert shy_mixed == pytest.approx(0.0)
    assert float(np.sum(w_mixed)) == pytest.approx(1.0, abs=1e-9)
    assert w_mixed[0] > base_w[0] and w_mixed[1] < base_w[1]

    # 3b. All 4 sleeves negative -> NO re-leveraging; released weight routed to shy_overflow!
    w_all_neg, shy_all_neg = apply_rattray_negative_trend_damp(
        base_w, np.array([-0.10, -0.10, -0.10, -0.10]), max_damp=0.35
    )
    assert shy_all_neg == pytest.approx(0.35, abs=1e-9)
    assert float(np.sum(w_all_neg)) == pytest.approx(0.65, abs=1e-9)
    assert np.allclose(w_all_neg, base_w * 0.65, atol=1e-9)

    # 4. Monthly trigger, intra-month retention, 3% drift band, and all-negative SHY overflow end-to-end
    start = date(2026, 4, 1)
    records: list[SleeveDayRecord] = []
    nav = dict.fromkeys(SLEEVE_KEYS, 1.0)
    for i in range(140):
        d = start + timedelta(days=i)
        r = {
            "us_macro": -0.0008 + (0.0003 if i % 2 == 0 else -0.0002),
            "us_sqm": -0.0010 + (0.0004 if i % 3 == 0 else -0.0002),
            "hk_etf": -0.0012 + (0.0005 if i % 2 == 1 else -0.0003),
            "hk_bluechip": -0.0015 + (0.0006 if i % 4 == 0 else -0.0002),
        }
        if i == 0:
            r = dict.fromkeys(SLEEVE_KEYS, 0.0)
        for k in SLEEVE_KEYS:
            nav[k] *= 1.0 + r[k]
        records.append(
            SleeveDayRecord(
                session=d,
                nav=dict(nav),
                daily_return=r,
                defensive_slack=dict.fromkeys(SLEEVE_KEYS, 0.10),
            )
        )
    store = SleeveHistoryStore(records=records)
    asof_aug = records[-1].session  # 2026-08-18

    # All-negative 126d returns -> positive shy_overflow_weight!
    dec_neg = compute_bob1_monthly_allocation(asof_aug, store, mode="hrp_strategic")
    assert dec_neg.shy_overflow_weight > Decimal("0.05")
    assert (
        sum(dec_neg.sleeve_weights.values(), Decimal(0)) + dec_neg.shy_overflow_weight
        == Decimal("1.00000000")
    )

    # Intra-month call returns RETAINED_INTRA_MONTH without changing weights
    dec_intra = compute_bob1_monthly_allocation(
        asof_aug, store, prev_allocation_state=dec_neg.updated_state, mode="hrp_strategic"
    )
    assert dec_intra.diagnostics["action"] == "RETAINED_INTRA_MONTH"
    assert dec_intra.sleeve_weights == dec_neg.sleeve_weights

    # Next month with tiny (<3%) perturbation -> RETAINED_DRIFT_BAND
    prior_close = AllocationState(
        current_weights={
            k: dec_neg.sleeve_weights[k]
            + (Decimal("0.00500000") if k == "us_macro" else Decimal("-0.00500000") if k == "us_sqm" else Decimal("0"))
            for k in SLEEVE_KEYS
        },
        shy_overflow_weight=dec_neg.shy_overflow_weight,
        last_eval_month="2026-07",
        last_eval_asof="2026-07-31",
        last_rebalance_asof="2026-07-31",
        allocator_mode="hrp_strategic",
    )
    dec_band = compute_bob1_monthly_allocation(
        asof_aug, store, prev_allocation_state=prior_close, mode="hrp_strategic", drift_band=0.03
    )
    assert dec_band.diagnostics["action"] == "RETAINED_DRIFT_BAND"
    assert dec_band.sleeve_weights == prior_close.current_weights


# ---------------------------------------------------------------------------
# 3. Composite BoB #1 Integration, Rattray Overflow, LiveSleeveState & Back-Compat
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not HAS_TM_BOTH_CACHE, reason="Frozen TradeMaster US/HK caches not present")
def test_composite_bob1_rattray_overflow_live_state_and_tranche_carry(tmp_path: Path) -> None:
    # 3a. Explicit Rattray shy_overflow routes directly to SHY.US under bob1_rattray_overflow
    ovf_weights = SleeveWeights(
        us_macro=Decimal("0.20000000"),
        us_sqm=Decimal("0.20000000"),
        hk_etf=Decimal("0.20000000"),
        hk_bluechip=Decimal("0.20000000"),
        shy_overflow=Decimal("0.20000000"),
    )
    plan_ovf = build_weekly_plan(
        asof_date=date(2026, 11, 13),
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        sleeve_weights=ovf_weights,
        strategy_profile="bob1",
    )
    assert plan_ovf.sleeve_weights["shy_overflow"] == "0.20000000"
    shy_target = plan_ovf.target_map()[US_DEFENSIVE_SYMBOL]
    assert shy_target.sleeve_contributions[BOB1_RATTRAY_OVERFLOW_KEY] == "0.20000000"
    us_b, hk_b = _plan_market_budget_weights(plan_ovf)
    assert us_b == pytest.approx(0.60)
    assert hk_b == pytest.approx(0.40)

    # 3b. LiveSleeveState reconstructs dynamic BoB #1 weights, us_sqm_weights & tranche_state
    live_pw = {t.symbol: float(t.portfolio_weight) for t in plan_ovf.targets}
    live_state = LiveSleeveState.from_live_portfolio_weights(live_pw, previous_plan=plan_ovf)
    assert live_state.us_macro_tranche_state is not None
    assert live_state.us_macro_tranche_state["step"] == 1
    assert live_state.us_macro_weights is not None
    assert live_state.us_sqm_weights is not None
    assert US_DEFENSIVE_SYMBOL in live_state.us_sqm_weights
    assert live_state.hk_etf_weights is not None
    assert live_state.hk_bluechip_weights is not None
    # Verify SHY attribution separated Rattray overflow from us_macro (0.20 * 0.6783 = 0.1357 -> ~0.6783 sleeve weight)
    assert live_state.us_macro_weights[US_DEFENSIVE_SYMBOL] == pytest.approx(0.6783416, abs=1e-4)

    # 3c. Consecutive CLI BoB #1 weeks carry tranche_state & stay idempotent on same-day re-run
    out_dir = tmp_path / "plans"
    state_dir = tmp_path / "state"
    assert (
        cli_main(
            [
                "plan",
                "--from-cache",
                "--asof",
                "2026-11-06",
                "--us-cache-dir",
                str(TM_US_CACHE_DIR),
                "--hk-cache-dir",
                str(TM_HK_CACHE_DIR),
                "--out-dir",
                str(out_dir),
                "--state-dir",
                str(state_dir),
            ]
        )
        == 0
    )
    p06 = load_weekly_plan(out_dir / "plan_20261106.json")
    assert p06.summary["strategy_profile"] == "bob1"
    assert p06.sleeve_diagnostics["us_macro_allweather_v4"]["tranche_state"]["step"] == 1

    args_13 = [
        "plan",
        "--from-cache",
        "--asof",
        "2026-11-13",
        "--us-cache-dir",
        str(TM_US_CACHE_DIR),
        "--hk-cache-dir",
        str(TM_HK_CACHE_DIR),
        "--out-dir",
        str(out_dir),
        "--state-dir",
        str(state_dir),
    ]
    assert cli_main(args_13) == 0
    p13_first = load_weekly_plan(out_dir / "plan_20261113.json")
    assert p13_first.sleeve_diagnostics["us_macro_allweather_v4"]["tranche_state"]["step"] == 2
    assert p13_first.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "RETAINED_INTRA_MONTH"

    # Re-running the same date is 100% target and diagnostics idempotent
    assert cli_main(args_13) == 0
    p13_second = load_weekly_plan(out_dir / "plan_20261113.json")
    assert [t.to_dict() for t in p13_second.targets] == [t.to_dict() for t in p13_first.targets]
    assert p13_second.sleeve_diagnostics == p13_first.sleeve_diagnostics


def test_bob1_cadence_preset_and_backward_compat_plan_20261126() -> None:
    b1 = SleeveCadences.bob1()
    assert (b1.us_macro_weeks, b1.us_sqm_weeks, b1.hk_etf_weeks, b1.hk_bluechip_weeks) == (
        1,
        1,
        1,
        1,
    )

    prod_plan_path = REPO_ROOT / "plans" / "plan_20261126.json"
    if not prod_plan_path.exists():
        pytest.skip("plans/plan_20261126.json not present in checkout")

    loaded = load_weekly_plan(prod_plan_path)
    assert loaded.asof_date == date(2026, 11, 26)
    assert loaded.plan_sha256 == "f3a5f11795873ed943dd86cf85d254e35f4a553c7e03d87f1fcb278b60cc319c"
    assert loaded.summary["cadence_profile"] == "hybrid_c"
    us_b, hk_b = _plan_market_budget_weights(loaded)
    assert us_b == pytest.approx(0.70)
    assert hk_b == pytest.approx(0.30)

    # LiveSleeveState also cleanly parses legacy plan_20261126.json
    live_pw: dict[str, float] = {t.symbol: float(t.portfolio_weight) for t in loaded.targets}
    st = LiveSleeveState.from_live_portfolio_weights(live_pw, previous_plan=loaded)
    assert st.us_macro_prev_regime is not None
    assert st.us_sqm_weights is not None
    assert len(st.us_sqm_held_stocks) == 10
    assert st.hk_bluechip_weights is not None
    md = _format_plan_markdown(loaded)
    assert "35.00% us_macro_allweather_v1" in md
    assert "20.00% hk_etf_southbound_rot_v1" in md
    raw_info: dict[str, Any] = loaded.to_dict()
    assert raw_info["plan_sha256"] == loaded.plan_sha256


def test_l0a_regression_monthly_drift_band_same_day_rerun_without_prev_plan_unit(
    tmp_path: Path,
) -> None:
    """Candidate L0-A unit regression: same-day re-run with `previous_plan=None` + `state_dir`
    at a Month-2 `RETAINED_DRIFT_BAND` (and `REBALANCED` / `INITIALIZED`) boundary must never
    bypass the 3% drift band or clobber persisted `bob1_allocation_state.json`.
    """
    start = date(2026, 4, 1)
    records: list[SleeveDayRecord] = []
    nav = dict.fromkeys(SLEEVE_KEYS, 1.0)
    for i in range(160):
        d = start + timedelta(days=i)
        r = {
            "us_macro": 0.0004 + (0.0003 if i % 2 == 0 else -0.0002),
            "us_sqm": 0.0005 + (0.0004 if i % 3 == 0 else -0.0002),
            "hk_etf": 0.0003 + (0.0005 if i % 2 == 1 else -0.0003),
            "hk_bluechip": 0.0002 + (0.0006 if i % 4 == 0 else -0.0002),
        }
        if i == 0:
            r = dict.fromkeys(SLEEVE_KEYS, 0.0)
        for k in SLEEVE_KEYS:
            nav[k] *= 1.0 + r[k]
        records.append(
            SleeveDayRecord(
                session=d,
                nav=dict(nav),
                daily_return=r,
                defensive_slack=dict.fromkeys(SLEEVE_KEYS, 0.15),
            )
        )
    store = SleeveHistoryStore(records=records)
    d_m2 = date(2026, 9, 4)  # Month 2 boundary
    d_m2_next = date(2026, 9, 7)

    # Probe exact M2 target weights so we can seed M1 weights <3% away (RETAINED_DRIFT_BAND)
    probe = compute_bob1_monthly_allocation(d_m2, store, mode="hrp_strategic")
    m1_weights = {
        k: probe.sleeve_weights[k]
        + (
            Decimal("0.00500000")
            if k == "us_macro"
            else Decimal("-0.00500000")
            if k == "us_sqm"
            else Decimal("0")
        )
        for k in SLEEVE_KEYS
    }
    state_dir = tmp_path / "state"
    alloc_path = state_dir / "bob1_allocation_state.json"
    m1_state = AllocationState(
        current_weights=m1_weights,
        shy_overflow_weight=Decimal("0.00000000"),
        last_eval_month="2026-08",
        last_eval_asof="2026-08-28",
        last_rebalance_asof="2026-08-28",
        allocator_mode="hrp_strategic",
    )
    save_allocation_state(m1_state, alloc_path)

    # Run 1 on M2 boundary -> RETAINED_DRIFT_BAND (retains m1_weights, stores shallow prior_state)
    prev1 = _resolve_prev_allocation_state(
        d_m2, previous_plan=None, state_dir=state_dir, allocator_mode="hrp_strategic"
    )
    assert prev1 is not None and prev1.last_eval_asof == "2026-08-28"
    dec1 = compute_bob1_monthly_allocation(d_m2, store, prev1, mode="hrp_strategic")
    assert dec1.diagnostics["action"] == "RETAINED_DRIFT_BAND"
    assert dec1.sleeve_weights == m1_weights
    assert dec1.updated_state.prior_state is not None
    assert "prior_state" not in dec1.updated_state.prior_state  # O(1) shallow bound
    save_allocation_state(dec1.updated_state, alloc_path)

    # Run 2 (same-day re-run on d_m2 with previous_plan=None): MUST NOT fall back to None/INITIALIZED!
    prev2 = _resolve_prev_allocation_state(
        d_m2, previous_plan=None, state_dir=state_dir, allocator_mode="hrp_strategic"
    )
    assert prev2 is not None and prev2.last_eval_asof == "2026-08-28"
    dec2 = compute_bob1_monthly_allocation(d_m2, store, prev2, mode="hrp_strategic")
    assert dec2.diagnostics["action"] == "RETAINED_DRIFT_BAND"
    assert dec2.sleeve_weights == m1_weights
    assert dec2.diagnostics["max_drift"] == dec1.diagnostics["max_drift"]
    assert dec2.updated_state.to_dict() == dec1.updated_state.to_dict()
    save_allocation_state(dec2.updated_state, alloc_path)

    # Subsequent intra-month week (d_m2_next) sees last_eval_month=2026-09 and retains m1_weights
    prev3 = _resolve_prev_allocation_state(
        d_m2_next, previous_plan=None, state_dir=state_dir, allocator_mode="hrp_strategic"
    )
    assert prev3 is not None and prev3.last_eval_month == "2026-09"
    dec3 = compute_bob1_monthly_allocation(d_m2_next, store, prev3, mode="hrp_strategic")
    assert dec3.diagnostics["action"] == "RETAINED_INTRA_MONTH"
    assert dec3.sleeve_weights == m1_weights


@pytest.mark.skipif(not HAS_TM_BOTH_CACHE, reason="Frozen TradeMaster US/HK caches not present")
def test_l0a_regression_build_weekly_plan_month2_drift_band_same_day_rerun(
    tmp_path: Path,
) -> None:
    """End-to-end Candidate L0-A regression on `build_weekly_plan(..., previous_plan=None, state_dir=...)`:
    Month-2 `RETAINED_DRIFT_BAND`, Month-2 `REBALANCED`, and Month-1 `INITIALIZED` same-day re-runs
    produce bit-for-bit identical `sleeve_weights`, `action`, `max_drift`, `targets`, and `plan_sha256`.
    """
    asof_m2 = date(2026, 11, 13)
    fixed_ts = datetime(2026, 11, 14, 0, 0, 0, tzinfo=UTC)

    # 1. Cold-start INITIALIZED same-day re-run (previous_plan=None, state_dir=init_state)
    init_state = tmp_path / "init_state"
    p_init_1 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        state_dir=init_state,
        generated_at_utc=fixed_ts,
    )
    p_init_2 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        state_dir=init_state,
        generated_at_utc=fixed_ts,
    )
    assert p_init_1.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "INITIALIZED"
    assert p_init_2.plan_sha256 == p_init_1.plan_sha256
    assert p_init_2.sleeve_weights == p_init_1.sleeve_weights

    # 2. Month-2 RETAINED_DRIFT_BAND same-day re-run (previous_plan=None, state_dir=band_state)
    band_state = tmp_path / "band_state"
    m1_close_w = {
        "us_macro": Decimal(p_init_1.sleeve_weights["us_macro_allweather_v4"])
        + Decimal("0.00500000"),
        "us_sqm": Decimal(p_init_1.sleeve_weights["us_sector_quality_mom_v2"])
        - Decimal("0.00500000"),
        "hk_etf": Decimal(p_init_1.sleeve_weights["hk_etf_southbound_rot_v2"]),
        "hk_bluechip": Decimal(p_init_1.sleeve_weights["hk_southbound_bluechip_v2"]),
    }
    save_allocation_state(
        AllocationState(
            current_weights=m1_close_w,
            shy_overflow_weight=Decimal("0.00000000"),
            last_eval_month="2026-10",
            last_eval_asof="2026-10-30",
            last_rebalance_asof="2026-10-30",
            allocator_mode="hrp_strategic",
        ),
        band_state / "bob1_allocation_state.json",
    )

    p_band_1 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        previous_plan=None,
        state_dir=band_state,
        generated_at_utc=fixed_ts,
    )
    p_band_2 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        previous_plan=None,
        state_dir=band_state,
        generated_at_utc=fixed_ts,
    )
    assert p_band_1.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "RETAINED_DRIFT_BAND"
    assert Decimal(p_band_1.sleeve_weights["us_macro_allweather_v4"]) == m1_close_w["us_macro"]
    assert p_band_2.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "RETAINED_DRIFT_BAND"
    assert p_band_2.sleeve_weights == p_band_1.sleeve_weights
    assert p_band_2.plan_sha256 == p_band_1.plan_sha256
    persisted_band = load_allocation_state(band_state / "bob1_allocation_state.json")
    assert persisted_band is not None
    assert persisted_band.current_weights == m1_close_w
    assert persisted_band.last_eval_month == "2026-11"
    assert persisted_band.prior_state is not None
    assert persisted_band.prior_state["last_eval_month"] == "2026-10"

    # 3. Month-2 REBALANCED same-day re-run (previous_plan=None, state_dir=reb_state)
    reb_state = tmp_path / "reb_state"
    save_allocation_state(
        AllocationState(
            current_weights={
                "us_macro": Decimal("0.55000000"),
                "us_sqm": Decimal("0.15000000"),
                "hk_etf": Decimal("0.15000000"),
                "hk_bluechip": Decimal("0.15000000"),
            },
            shy_overflow_weight=Decimal("0.00000000"),
            last_eval_month="2026-10",
            last_eval_asof="2026-10-30",
            last_rebalance_asof="2026-10-30",
            allocator_mode="hrp_strategic",
        ),
        reb_state / "bob1_allocation_state.json",
    )
    p_reb_1 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        previous_plan=None,
        state_dir=reb_state,
        generated_at_utc=fixed_ts,
    )
    p_reb_2 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        previous_plan=None,
        state_dir=reb_state,
        generated_at_utc=fixed_ts,
    )
    assert p_reb_1.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "REBALANCED"
    assert p_reb_2.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "REBALANCED"
    assert p_reb_2.sleeve_weights == p_reb_1.sleeve_weights
    assert p_reb_2.plan_sha256 == p_reb_1.plan_sha256


def test_active_risk_hrp_de_cash_trap_math_and_validation(tmp_path: Path) -> None:
    """Verify F2 (`active_risk_hrp`) correlation preservation, denominator safety, de-cash-trap
    monotonicity, strict bounds, mode parsing, and AllocationState JSON persistence round-trip.
    """
    rng = np.random.default_rng(20261201)
    n = 160
    # Sleeve 2 (hk_etf) simulates a cash-parked defensive regime: tiny realized vol (~2% ann)
    # because 80% of capital sits in 3053.HK cash, while Sleeves 0/1/3 remain invested (~15% ann).
    base_rets = rng.normal(0.0003, 0.0095, size=(n, 4))
    base_rets[:, 2] = rng.normal(0.00005, 0.0012, size=n)
    slacks = np.full((n, 4), 0.10, dtype=np.float64)
    slacks[:, 2] = 0.85  # 85% defensive slack -> invested_frac clamped to active_vol_floor=0.35

    cov_raw = build_annualized_lw_cov(base_rets, lookback=126, overlap_k=5, vol_floor=0.05)
    cov_act = build_active_risk_lw_cov(
        base_rets, slacks, lookback=126, overlap_k=5, vol_floor=0.05, active_vol_floor=0.35
    )

    vols_raw = np.sqrt(np.diag(cov_raw))
    vols_act = np.sqrt(np.diag(cov_act))
    corr_raw = cov_raw / np.outer(vols_raw, vols_raw)
    corr_act = cov_act / np.outer(vols_act, vols_act)
    assert float(np.max(np.abs(corr_act - corr_raw))) < 1e-12

    expected_inv = np.maximum(1.0 - np.mean(slacks[-126:], axis=0), 0.35)
    assert np.allclose(vols_act, vols_raw / expected_inv, rtol=1e-12, atol=1e-12)
    assert expected_inv[2] == pytest.approx(0.35, abs=1e-12)

    w_raw = solve_hrp(cov_raw, min_w=0.05, max_w=0.60)
    w_act = active_risk_hrp(
        base_rets, slacks, lookback=126, overlap_k=5, min_w=0.05, max_w=0.60, active_vol_floor=0.35
    )
    assert float(np.sum(w_act)) == pytest.approx(1.0, abs=1e-12)
    assert bool(np.all(w_act >= 0.05 - 1e-12)) and bool(np.all(w_act <= 0.60 + 1e-12))
    # De-cash-trap monotonicity: cash-parked sleeve gets strictly LESS weight than raw HRP
    assert float(w_act[2]) < float(w_raw[2]) - 0.10

    # Denominator safety at 100% cash (mean_slack == 1.0): zero division-by-zero / NaN
    all_cash_slacks = np.ones((n, 4), dtype=np.float64)
    cov_cash = build_active_risk_lw_cov(base_rets, all_cash_slacks, active_vol_floor=0.35)
    assert bool(np.all(np.isfinite(cov_cash)))
    assert np.allclose(np.sqrt(np.diag(cov_cash)), vols_raw / 0.35, rtol=1e-12, atol=1e-12)

    # Strict validation for invalid active_vol_floor & allocator_mode
    with pytest.raises(ValueError, match="active_vol_floor"):
        build_active_risk_lw_cov(base_rets, slacks, active_vol_floor=0.0)
    with pytest.raises(ValueError, match="active_vol_floor"):
        build_active_risk_lw_cov(base_rets, slacks, active_vol_floor=1.2)
    with pytest.raises(ValueError, match="Unsupported allocator_mode"):
        parse_allocator_mode("unknown_allocator")
    assert parse_allocator_mode(None) == "hrp_strategic"
    assert parse_allocator_mode("active_risk_hrp") == "active_risk_hrp"

    # AllocationState JSON persistence preserves allocator_mode="active_risk_hrp" verbatim
    st = AllocationState(
        current_weights={
            "us_macro": Decimal("0.30000000"),
            "us_sqm": Decimal("0.40000000"),
            "hk_etf": Decimal("0.15000000"),
            "hk_bluechip": Decimal("0.15000000"),
        },
        shy_overflow_weight=Decimal("0.00000000"),
        last_eval_month="2026-11",
        last_eval_asof="2026-11-26",
        last_rebalance_asof="2026-11-26",
        allocator_mode="active_risk_hrp",
    )
    st_path = tmp_path / "alloc.json"
    save_allocation_state(st, st_path)
    reloaded = load_allocation_state(st_path)
    assert reloaded is not None
    assert reloaded.allocator_mode == "active_risk_hrp"
    assert reloaded.current_weights == st.current_weights
    with pytest.raises(ValueError, match="Unsupported allocator_mode"):
        AllocationState.from_dict({**st.to_dict(), "allocator_mode": "typo_mode"})


def test_active_risk_hrp_zero_rattray_overflow_all_negative_and_warmup() -> None:
    """F2 (`active_risk_hrp`) uses warmup prior before `warmup=25` obs and NEVER emits
    `shy_overflow > 0` even when all 4 sleeves have deeply negative trailing 126d returns.
    """
    start = date(2026, 1, 2)
    records: list[SleeveDayRecord] = []
    nav = dict.fromkeys(SLEEVE_KEYS, 1.0)
    rng = np.random.default_rng(42)
    for i in range(160):
        d = start + timedelta(days=i)
        if i == 0:
            r = dict.fromkeys(SLEEVE_KEYS, 0.0)
        else:
            r = {
                "us_macro": float(-0.0012 + rng.normal(0.0, 0.005)),
                "us_sqm": float(-0.0015 + rng.normal(0.0, 0.008)),
                "hk_etf": float(-0.0018 + rng.normal(0.0, 0.004)),
                "hk_bluechip": float(-0.0020 + rng.normal(0.0, 0.011)),
            }
        for k in SLEEVE_KEYS:
            nav[k] *= 1.0 + r[k]
        records.append(
            SleeveDayRecord(
                session=d,
                nav=dict(nav),
                daily_return=r,
                defensive_slack={
                    "us_macro": 0.25,
                    "us_sqm": 0.10,
                    "hk_etf": 0.75,
                    "hk_bluechip": 0.40,
                },
            )
        )
    store = SleeveHistoryStore(records=records)

    # Warmup (<25 return obs): falls back to DEFAULT_WARMUP_PRIOR with shy_overflow == 0
    dec_warm = compute_bob1_monthly_allocation(
        records[10].session, store, mode="active_risk_hrp"
    )
    assert dec_warm.diagnostics["used_warmup_prior"] is True
    assert dec_warm.shy_overflow_weight == Decimal("0.00000000")
    assert dec_warm.sleeve_weights["us_macro"] == Decimal("0.35000000")

    # All-negative 126d regime: hrp_strategic triggers Rattray shy_overflow > 0, active_risk_hrp == 0
    eval_date = records[-1].session
    dec_hrp = compute_bob1_monthly_allocation(eval_date, store, mode="hrp_strategic")
    dec_f2 = compute_bob1_monthly_allocation(eval_date, store, mode="active_risk_hrp")
    assert dec_hrp.shy_overflow_weight > Decimal("0.00000000")
    assert dec_f2.shy_overflow_weight == Decimal("0.00000000")
    assert sum(dec_f2.sleeve_weights.values(), Decimal(0)) == Decimal("1.00000000")
    for k in SLEEVE_KEYS:
        assert Decimal("0.05000000") <= dec_f2.sleeve_weights[k] <= Decimal("0.60000000")
    assert dec_f2.diagnostics["active_vol_floor"] == pytest.approx(0.35)
    assert dec_f2.diagnostics["mean_slack_126d"]["hk_etf"] == pytest.approx(0.75, abs=1e-6)
    assert dec_f2.diagnostics["invested_frac_126d"]["hk_etf"] == pytest.approx(0.35, abs=1e-6)
    assert dec_f2.diagnostics["ann_vols"]["hk_etf"] > dec_f2.diagnostics["raw_ann_vols"]["hk_etf"]


_LOOP_ENG_ALLOC_ROOT = Path("/home/obscure/TradeMaster/studies/fundconnect-202611/loop_eng_alloc")
_PRELOCKBOX_JSON = _LOOP_ENG_ALLOC_ROOT / "data" / "prelockbox_sleeves_le20241231.json"


@pytest.mark.skipif(
    not (_PRELOCKBOX_JSON.exists() and (_LOOP_ENG_ALLOC_ROOT / "track_core_sat" / "allocators_loop1.py").exists()),
    reason="TradeMaster loop_eng_alloc reference artifacts not present",
)
def test_active_risk_hrp_exact_parity_against_loop_eng_alloc_reference() -> None:
    """Prove exact numerical parity (`<= 1e-12` float / exact Fixed8) between production
    `active_risk_hrp` and the Blind-Lockbox-promoted `F2_CS1_ActiveRisk_HRP` reference.
    """
    import importlib.util
    import json
    import sys

    verifier_dir = str(_LOOP_ENG_ALLOC_ROOT / "verifier")
    track_dir = str(_LOOP_ENG_ALLOC_ROOT / "track_core_sat")
    inserted: list[str] = []
    for p in (verifier_dir, track_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
            inserted.append(p)
    try:
        spec = importlib.util.spec_from_file_location(
            "tm_allocators_loop1_ref",
            _LOOP_ENG_ALLOC_ROOT / "track_core_sat" / "allocators_loop1.py",
        )
        assert spec is not None and spec.loader is not None
        ref_mod = importlib.util.module_from_spec(spec)
        sys.modules["tm_allocators_loop1_ref"] = ref_mod
        spec.loader.exec_module(ref_mod)
    finally:
        sys.modules.pop("tm_allocators_loop1_ref", None)
        for p in inserted:
            if p in sys.path:
                sys.path.remove(p)

    raw = json.loads(_PRELOCKBOX_JSON.read_text(encoding="utf-8"))
    dates_str: list[str] = list(raw["dates"])
    mode_data = raw["modes"]["ibkr_calib"]
    rets_4 = np.asarray(mode_data["sleeve_returns_4col"], dtype=np.float64)
    slacks_4 = np.asarray(mode_data["sleeve_slack_4col"], dtype=np.float64)

    # Reconstruct exact causal SleeveHistoryStore matching prelockbox arrays
    navs = np.cumprod(1.0 + rets_4, axis=0)
    records = [
        SleeveDayRecord(
            session=date.fromisoformat(dates_str[i]),
            nav={k: float(navs[i, j]) for j, k in enumerate(SLEEVE_KEYS)},
            daily_return={k: float(rets_4[i, j]) for j, k in enumerate(SLEEVE_KEYS)},
            defensive_slack={k: float(slacks_4[i, j]) for j, k in enumerate(SLEEVE_KEYS)},
        )
        for i in range(len(dates_str))
    ]
    store = SleeveHistoryStore(records=records)

    ref_weight_fn = ref_mod.make_active_risk_hrp(active_vol_floor=0.35)()
    # Check warmup (<25), short history (60 < 126), bear market 2022, and late 2024 boundaries
    check_indices = [15, 60, 250, 750, 1050, len(dates_str) - 1]
    for t_idx in check_indices:
        asof_d = date.fromisoformat(dates_str[t_idx])
        w_ref = np.asarray(ref_weight_fn(t_idx, dates_str, rets_4, slacks_4), dtype=np.float64)

        dec = compute_bob1_monthly_allocation(asof_d, store, mode="active_risk_hrp")
        assert dec.shy_overflow_weight == Decimal("0.00000000")
        w_prod_dec = np.array([float(dec.sleeve_weights[k]) for k in SLEEVE_KEYS], dtype=np.float64)
        assert float(np.max(np.abs(w_prod_dec - w_ref))) <= 1e-7

        if t_idx >= 25:
            cov_ref = ref_mod.build_active_risk_cov(
                rets_4, slacks_4, t_idx, lookback=126, vol_floor=0.05, active_vol_floor=0.35
            )
            cov_prod = build_active_risk_lw_cov(
                rets_4[1 : t_idx + 1],
                slacks_4[: t_idx + 1],
                lookback=126,
                overlap_k=5,
                vol_floor=0.05,
                active_vol_floor=0.35,
            )
            assert float(np.max(np.abs(cov_prod - cov_ref))) < 1e-12
            w_prod_f = active_risk_hrp(
                rets_4[1 : t_idx + 1],
                slacks_4[: t_idx + 1],
                lookback=126,
                overlap_k=5,
                min_w=0.05,
                max_w=0.60,
                vol_floor=0.05,
                active_vol_floor=0.35,
            )
            assert float(np.max(np.abs(w_prod_f - w_ref))) < 1e-12


@pytest.mark.skipif(not HAS_TM_BOTH_CACHE, reason="Frozen TradeMaster US/HK caches not present")
def test_active_risk_hrp_cli_default_mode_switch_and_same_day_idempotency(
    tmp_path: Path,
) -> None:
    """Verify CLI default `active_risk_hrp`, clean `hrp_strategic -> active_risk_hrp` mode switch,
    and Month-2 `RETAINED_DRIFT_BAND` / `REBALANCED` same-day re-run idempotency.
    """
    out_dir = tmp_path / "cli_plans"
    cli_state = tmp_path / "cli_state"
    assert (
        cli_main(
            [
                "plan",
                "--from-cache",
                "--asof",
                "2026-11-13",
                "--us-cache-dir",
                str(TM_US_CACHE_DIR),
                "--hk-cache-dir",
                str(TM_HK_CACHE_DIR),
                "--out-dir",
                str(out_dir),
                "--state-dir",
                str(cli_state),
            ]
        )
        == 0
    )
    p_cli = load_weekly_plan(out_dir / "plan_20261113.json")
    assert p_cli.summary["strategy_profile"] == "bob1"
    assert p_cli.summary["allocator_mode"] == "active_risk_hrp"
    assert Decimal(p_cli.summary["shy_overflow_weight"]) == Decimal("0.00000000")
    us_b, hk_b = _plan_market_budget_weights(p_cli)
    assert us_b + hk_b == pytest.approx(1.0, abs=1e-8)
    persisted_cli = load_allocation_state(cli_state / "bob1_allocation_state.json")
    assert persisted_cli is not None
    assert persisted_cli.allocator_mode == "active_risk_hrp"
    assert "active_risk_hrp" in _format_plan_markdown(p_cli)

    # Mode-switch migration: older hrp_strategic state on disk -> clean active_risk_hrp INITIALIZED
    # + bit-identical same-day re-run with previous_plan=None
    asof_m2 = date(2026, 11, 13)
    fixed_ts = datetime(2026, 11, 14, 0, 0, 0, tzinfo=UTC)
    hist_src = (cli_state / "bob1_sleeve_history.json").read_text(encoding="utf-8")
    mig_state = tmp_path / "mig_state"
    mig_state.mkdir(parents=True, exist_ok=True)
    (mig_state / "bob1_sleeve_history.json").write_text(hist_src, encoding="utf-8")
    save_allocation_state(
        AllocationState(
            current_weights={
                "us_macro": Decimal("0.40000000"),
                "us_sqm": Decimal("0.30000000"),
                "hk_etf": Decimal("0.20000000"),
                "hk_bluechip": Decimal("0.10000000"),
            },
            shy_overflow_weight=Decimal("0.00000000"),
            last_eval_month="2026-10",
            last_eval_asof="2026-10-30",
            last_rebalance_asof="2026-10-30",
            allocator_mode="hrp_strategic",
        ),
        mig_state / "bob1_allocation_state.json",
    )
    p_mig_1 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="active_risk_hrp",
        previous_plan=None,
        state_dir=mig_state,
        generated_at_utc=fixed_ts,
    )
    p_mig_2 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="active_risk_hrp",
        previous_plan=None,
        state_dir=mig_state,
        generated_at_utc=fixed_ts,
    )
    assert p_mig_1.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "INITIALIZED"
    assert p_mig_1.summary["allocator_mode"] == "active_risk_hrp"
    assert p_mig_2.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "INITIALIZED"
    assert p_mig_2.plan_sha256 == p_mig_1.plan_sha256
    assert p_mig_2.sleeve_weights == p_mig_1.sleeve_weights
    persisted_mig = load_allocation_state(mig_state / "bob1_allocation_state.json")
    assert persisted_mig is not None
    assert persisted_mig.allocator_mode == "active_risk_hrp"
    assert persisted_mig.prior_state is None

    # Month-2 RETAINED_DRIFT_BAND same-day re-run under active_risk_hrp
    band_state = tmp_path / "f2_band_state"
    band_state.mkdir(parents=True, exist_ok=True)
    (band_state / "bob1_sleeve_history.json").write_text(hist_src, encoding="utf-8")
    m1_close_w = {
        "us_macro": Decimal(p_mig_1.sleeve_weights["us_macro_allweather_v4"])
        + Decimal("0.00500000"),
        "us_sqm": Decimal(p_mig_1.sleeve_weights["us_sector_quality_mom_v2"])
        - Decimal("0.00500000"),
        "hk_etf": Decimal(p_mig_1.sleeve_weights["hk_etf_southbound_rot_v2"]),
        "hk_bluechip": Decimal(p_mig_1.sleeve_weights["hk_southbound_bluechip_v2"]),
    }
    save_allocation_state(
        AllocationState(
            current_weights=m1_close_w,
            shy_overflow_weight=Decimal("0.00000000"),
            last_eval_month="2026-10",
            last_eval_asof="2026-10-30",
            last_rebalance_asof="2026-10-30",
            allocator_mode="active_risk_hrp",
        ),
        band_state / "bob1_allocation_state.json",
    )
    p_b1 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="active_risk_hrp",
        previous_plan=None,
        state_dir=band_state,
        generated_at_utc=fixed_ts,
    )
    p_b2 = build_weekly_plan(
        asof_date=asof_m2,
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="active_risk_hrp",
        previous_plan=None,
        state_dir=band_state,
        generated_at_utc=fixed_ts,
    )
    assert p_b1.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "RETAINED_DRIFT_BAND"
    assert p_b2.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "RETAINED_DRIFT_BAND"
    assert p_b2.plan_sha256 == p_b1.plan_sha256
    assert p_b2.sleeve_weights == p_b1.sleeve_weights


@pytest.mark.skipif(not HAS_TM_BOTH_CACHE, reason="Frozen TradeMaster US/HK caches not present")
def test_l1a_regression_historical_backfill_cannot_clobber_intra_month_allocation_state(
    tmp_path: Path,
) -> None:
    """Regression test for TLA+ Candidate L1-A (`L1_ActiveRiskHrpAllocator`):
    After Week 1 (`2026-11-06`) initializes `active_risk_hrp` and Week 2 (`2026-11-13`) runs
    `RETAINED_INTRA_MONTH` (advancing `bob1_sleeve_history.json` to `2026-11-13` while
    `last_eval_asof` stays `2026-11-06`), an out-of-order historical backfill for `2026-11-06`
    under `hrp_strategic` pointing at the live `state_dir` MUST NOT overwrite
    `bob1_allocation_state.json` or `bob1_sleeve_history.json`.
    """
    state_dir = tmp_path / "live_state"
    fixed_ts = datetime(2026, 11, 14, 0, 0, 0, tzinfo=UTC)

    p_w1 = build_weekly_plan(
        asof_date=date(2026, 11, 6),
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="active_risk_hrp",
        previous_plan=None,
        state_dir=state_dir,
        generated_at_utc=fixed_ts,
    )
    assert p_w1.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "INITIALIZED"

    p_w2 = build_weekly_plan(
        asof_date=date(2026, 11, 13),
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="active_risk_hrp",
        previous_plan=None,
        state_dir=state_dir,
        generated_at_utc=fixed_ts,
    )
    assert p_w2.sleeve_diagnostics[BOB1_ALLOCATOR_DIAG_KEY]["action"] == "RETAINED_INTRA_MONTH"
    live_alloc_before = load_allocation_state(state_dir / "bob1_allocation_state.json")
    live_hist_before = SleeveHistoryStore.load(state_dir / "bob1_sleeve_history.json")
    assert live_alloc_before is not None
    assert live_alloc_before.allocator_mode == "active_risk_hrp"
    assert live_alloc_before.last_eval_asof == "2026-11-06"
    assert live_hist_before.last_date == date(2026, 11, 13)

    # Out-of-order historical backfill on 2026-11-06 with legacy hrp_strategic against live state_dir
    p_bf = build_weekly_plan(
        asof_date=date(2026, 11, 6),
        refresh_data=False,
        us_cache_dir=TM_US_CACHE_DIR,
        hk_cache_dir=TM_HK_CACHE_DIR,
        strategy_profile="bob1",
        allocator_mode="hrp_strategic",
        previous_plan=None,
        state_dir=state_dir,
        generated_at_utc=fixed_ts,
    )
    assert p_bf.summary["allocator_mode"] == "hrp_strategic"

    # Live state_dir MUST remain completely intact (active_risk_hrp + history last_date == 2026-11-13)
    live_alloc_after = load_allocation_state(state_dir / "bob1_allocation_state.json")
    live_hist_after = SleeveHistoryStore.load(state_dir / "bob1_sleeve_history.json")
    assert live_alloc_after is not None
    assert live_alloc_after.to_dict() == live_alloc_before.to_dict()
    assert live_hist_after.last_date == date(2026, 11, 13)



