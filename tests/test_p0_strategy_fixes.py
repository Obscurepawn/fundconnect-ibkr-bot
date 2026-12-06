"""Regression tests for P0 strategy hygiene fixes (D1/D2, D3, staleness diagnostics, D4)."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from fundconnect_bot.config import US_EQUITY_STOCKS
from fundconnect_bot.data.calendars import get_exchange_calendar, us_close_and_cutoff
from fundconnect_bot.data.indexone import UsBarRecord, load_us_dataset_from_cache
from fundconnect_bot.strategies import portfolio_alloc, us_quality_mom
from fundconnect_bot.strategies.portfolio_alloc import _simulate_single_market_sleeve
from fundconnect_bot.strategies.us_quality_mom import (
    FINANCIAL_TTL_DAYS,
    _compute_pit_ttm_fundamentals,
    _parse_sec_reports_v2,
    compute_us_sqm_v2_daily_curve,
    compute_us_sqm_v2_targets,
)

TM_US_CACHE_DIR = Path("/home/obscure/TradeMaster/data/fundconnect_us")
HAS_TM_US_CACHE = (TM_US_CACHE_DIR / "indexone").exists() or (
    TM_US_CACHE_DIR / "us_eod.parquet"
).exists()


def _make_weekdays(start: date, count: int) -> list[date]:
    cal = get_exchange_calendar("US")
    end_probe = start + timedelta(days=int(count * 1.6) + 20)
    sessions = cal.sessions_in_range(start.isoformat(), end_probe.isoformat())
    return [ts.date() for ts in sessions[:count]]


def _make_bars(
    sessions: list[date],
    *,
    base_px: float = 100.0,
    daily_growth: float = 0.0008,
    wave: float = 0.004,
    phase: float = 0.0,
    freq: float = 0.73,
) -> list[UsBarRecord]:
    bars: list[UsBarRecord] = []
    px = base_px
    for i, sess in enumerate(sessions):
        mkt_osc = wave if i % 3 == 0 else (-0.5 * wave if i % 3 == 1 else 0.0)
        idio_osc = 0.5 * wave * math.sin((i + phase) * freq)
        ret = daily_growth + mkt_osc + idio_osc
        if i > 0:
            px *= 1.0 + ret
        open_px = px * 0.999
        high_px = px * 1.005
        bars.append(
            UsBarRecord(
                session=sess,
                raw_open=open_px,
                raw_close=px,
                adj_close=px,
                volume=1_000_000.0,
                raw_high=high_px,
                adj_high=high_px,
            )
        )
    return bars


def _make_quarter_row(
    symbol: str,
    fiscal_year: int,
    quarter: int,
    report_date: date,
    filing_date: date,
    *,
    currency: str = "USD",
    scale: float = 1.0,
    cik: str = "0001045810",
    revenue: float = 1000.0,
    gross_profit: float = 600.0,
    operating_income: float = 300.0,
    net_income: float = 240.0,
    total_assets: float = 4000.0,
    total_equity: float = 2200.0,
    operating_cash_flow: float = 350.0,
    free_cash_flow: float = 280.0,
) -> dict[str, Any]:
    return {
        "mapped_symbol": symbol,
        "symbol": symbol.removesuffix(".US"),
        "cik": cik,
        "period": f"Q{quarter}",
        "fiscalYear": fiscal_year,
        "date": report_date.isoformat(),
        "filingDate": filing_date.isoformat(),
        "acceptedDate": f"{filing_date.isoformat()} 16:30:00",
        "reportedCurrency": currency,
        "revenue": revenue * scale,
        "grossProfit": gross_profit * scale,
        "operatingIncome": operating_income * scale,
        "netIncome": net_income * scale,
        "totalAssets": total_assets * scale,
        "totalStockholdersEquity": total_equity * scale,
        "operatingCashFlow": operating_cash_flow * scale,
        "freeCashFlow": free_cash_flow * scale,
    }


def _make_8q_rows(
    symbol: str,
    end_report_date: date,
    *,
    currency: str = "USD",
    scale: float = 1.0,
    currencies_by_idx: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build 8 chronological quarterly filings ending on `end_report_date`."""
    rows: list[dict[str, Any]] = []
    # Anchor quarter schedule backwards in ~91-day steps
    for idx in range(8):
        back_q = 7 - idx
        rep_d = end_report_date - timedelta(days=91 * back_q)
        file_d = rep_d + timedelta(days=35)
        fy = 2024 + (idx // 4)
        q = (idx % 4) + 1
        ccy = currencies_by_idx[idx] if currencies_by_idx is not None else currency
        growth = 1.0 + 0.04 * idx
        rows.append(
            _make_quarter_row(
                symbol,
                fy,
                q,
                rep_d,
                file_d,
                currency=ccy,
                scale=scale,
                revenue=1000.0 * growth,
                gross_profit=(580.0 + 12.0 * idx) * growth,
                operating_income=(260.0 + 10.0 * idx) * growth,
                net_income=(210.0 + 8.0 * idx) * growth,
                total_assets=4000.0 * (1.0 + 0.02 * idx),
                total_equity=2200.0 * (1.0 + 0.025 * idx),
                operating_cash_flow=(310.0 + 11.0 * idx) * growth,
            )
        )
    return rows


def _make_synthetic_universe(
    n_sessions: int = 300,
    *,
    symbols: tuple[str, ...] = ("AAPL.US", "MSFT.US", "JNJ.US", "XOM.US", "NVDA.US"),
    ipo_offset_by_sym: dict[str, int] | None = None,
) -> tuple[list[date], dict[str, list[UsBarRecord]], list[dict[str, Any]]]:
    sessions = _make_weekdays(date(2025, 1, 2), n_sessions)
    offsets = ipo_offset_by_sym or {}
    eod: dict[str, list[UsBarRecord]] = {
        "SPY.US": _make_bars(sessions, base_px=500.0, daily_growth=0.0003, wave=0.002),
        "SHY.US": _make_bars(sessions, base_px=82.0, daily_growth=0.0001, wave=0.0001),
    }
    fund_rows: list[dict[str, Any]] = []
    last_rep = sessions[-1] - timedelta(days=60)
    for k, sym in enumerate(symbols):
        s0 = offsets.get(sym, 0)
        eod[sym] = _make_bars(
            sessions[s0:],
            base_px=100.0 + 15.0 * k,
            daily_growth=0.0012 + 0.0004 * k,
            wave=0.003 + 0.0005 * k,
            phase=1.7 * (k + 1),
            freq=0.61 + 0.13 * k,
        )
        fund_rows.extend(_make_8q_rows(sym, last_rep))
    return sessions, eod, fund_rows


# ---------------------------------------------------------------------------
# D1 / D2: Suffix-aligned IPOs & explicit interior-gap failure (live == replay)
# ---------------------------------------------------------------------------
def test_d1_d2_suffix_aligned_ipo_matches_live_and_replay() -> None:
    syms = ("AAPL.US", "MSFT.US", "JNJ.US", "XOM.US", "NVDA.US")
    sessions, eod, fund_rows = _make_synthetic_universe(
        n_sessions=300,
        symbols=syms,
        ipo_offset_by_sym={"NVDA.US": 120},  # 180 bars: contiguous trailing suffix
    )
    asof = sessions[-1]

    w_live, diag_live = compute_us_sqm_v2_targets(asof, eod, fund_rows)
    assert "NVDA.US" in diag_live["suffix_aligned_symbols"]
    assert "NVDA.US" in diag_live["selected"]
    assert len(diag_live["missing_on_asof_symbols"]) == len(US_EQUITY_STOCKS) - len(syms)
    assert diag_live["excluded_alignment_symbols"] == diag_live["missing_on_asof_symbols"]

    # Replay starting on `asof` performs the exact same cold-start evaluation at `asof` close
    curve_single = compute_us_sqm_v2_daily_curve(
        eod, fund_rows, start_date=asof, end_date=asof
    )
    assert curve_single["final_weights"] == w_live
    assert "NVDA.US" in curve_single["suffix_aligned_symbols"]

    # Multi-session replay spanning BEFORE IPO (idx=90) through AFTER IPO (idx=299)
    curve_span = compute_us_sqm_v2_daily_curve(
        eod, fund_rows, start_date=sessions[90], end_date=asof
    )
    assert len(curve_span["sessions"]) == len(sessions) - 90
    assert all(nav > 0.0 for nav in curve_span["navs"])
    assert "NVDA.US" in curve_span["final_held_stocks"]

    # Pre-IPO date in replay matches live evaluation on that exact pre-IPO date
    pre_ipo = sessions[90]
    w_pre_live, diag_pre_live = compute_us_sqm_v2_targets(pre_ipo, eod, fund_rows)
    curve_pre = compute_us_sqm_v2_daily_curve(
        eod, fund_rows, start_date=pre_ipo, end_date=pre_ipo
    )
    assert curve_pre["final_weights"] == w_pre_live
    assert "NVDA.US" in diag_pre_live["missing_on_asof_symbols"]
    assert "NVDA.US" not in diag_pre_live["suffix_aligned_symbols"]

    # Exact IPO day 1 (single bar, 0 returns): live & replay handle gracefully and agree
    ipo_day1 = sessions[120]
    w_day1_live, diag_day1_live = compute_us_sqm_v2_targets(ipo_day1, eod, fund_rows)
    curve_day1 = compute_us_sqm_v2_daily_curve(
        eod, fund_rows, start_date=ipo_day1, end_date=ipo_day1
    )
    assert curve_day1["final_weights"] == w_day1_live
    assert "NVDA.US" in diag_day1_live["suffix_aligned_symbols"]
    assert "NVDA.US" not in diag_day1_live["selected"]

    # Post-IPO warmup date (141 bars >= 127): live & replay match identically
    post_warmup = sessions[260]
    w_pw_live, diag_pw_live = compute_us_sqm_v2_targets(post_warmup, eod, fund_rows)
    curve_pw = compute_us_sqm_v2_daily_curve(
        eod, fund_rows, start_date=post_warmup, end_date=post_warmup
    )
    assert curve_pw["final_weights"] == w_pw_live
    assert "NVDA.US" in diag_pw_live["selected"]


def test_d1_d2_interior_gap_raises_value_error_in_both_live_and_replay() -> None:
    sessions, eod, fund_rows = _make_synthetic_universe(n_sessions=200)
    # Drop one interior bar from NVDA.US while keeping first and last bars intact
    nvda_gapped = [b for i, b in enumerate(eod["NVDA.US"]) if i != 100]
    eod_gapped = {**eod, "NVDA.US": nvda_gapped}
    asof = sessions[-1]

    with pytest.raises(ValueError, match=r"NVDA\.US.*align with SPY\.US"):
        compute_us_sqm_v2_targets(asof, eod_gapped, fund_rows)

    with pytest.raises(ValueError, match=r"NVDA\.US.*align with SPY\.US"):
        compute_us_sqm_v2_daily_curve(
            eod_gapped, fund_rows, start_date=sessions[150], end_date=asof
        )


def test_d1_d2_suffix_ipo_with_interior_gap_raises_in_both() -> None:
    sessions, eod, fund_rows = _make_synthetic_universe(
        n_sessions=200,
        ipo_offset_by_sym={"NVDA.US": 50},
    )
    eod_gapped = {**eod, "NVDA.US": [b for i, b in enumerate(eod["NVDA.US"]) if i != 40]}
    asof = sessions[-1]

    with pytest.raises(ValueError, match=r"NVDA\.US.*missing 1 interior"):
        compute_us_sqm_v2_targets(asof, eod_gapped, fund_rows)

    with pytest.raises(ValueError, match=r"NVDA\.US.*missing 1 interior"):
        compute_us_sqm_v2_daily_curve(
            eod_gapped, fund_rows, start_date=sessions[150], end_date=asof
        )


def test_d1_d2_extra_non_spy_session_and_duplicates_raise_in_both() -> None:
    sessions, eod, fund_rows = _make_synthetic_universe(n_sessions=180)
    asof = sessions[-1]

    # Duplicate bar while dropping adjacent bar (same length as SPY.US)
    dup_bars = list(eod["AAPL.US"])
    dup_bars[60] = dup_bars[59]
    eod_dup = {**eod, "AAPL.US": dup_bars}

    with pytest.raises(ValueError, match=r"AAPL\.US.*duplicate"):
        compute_us_sqm_v2_targets(asof, eod_dup, fund_rows)
    with pytest.raises(ValueError, match=r"AAPL\.US.*duplicate"):
        compute_us_sqm_v2_daily_curve(eod_dup, fund_rows, start_date=sessions[150], end_date=asof)

    # Extra Saturday bar not present in SPY.US (shorter suffix with foreign session)
    sat = sessions[100] + timedelta(days=(5 - sessions[100].weekday()) % 7)
    extra_bar = UsBarRecord(sat, 100.0, 100.0, 100.0, 1000.0, 101.0, 101.0)
    eod_extra = {**eod, "MSFT.US": sorted([*eod["MSFT.US"][50:], extra_bar], key=lambda b: b.session)}

    with pytest.raises(ValueError, match=r"MSFT\.US.*non-SPY"):
        compute_us_sqm_v2_targets(asof, eod_extra, fund_rows)
    with pytest.raises(ValueError, match=r"MSFT\.US.*non-SPY"):
        compute_us_sqm_v2_daily_curve(eod_extra, fund_rows, start_date=sessions[150], end_date=asof)


# ---------------------------------------------------------------------------
# D3: Multi-currency dimensionless ADR ratios + uniform-currency TTM guard
# ---------------------------------------------------------------------------
def test_d3_non_usd_adr_ratios_are_parsed_and_scale_invariant() -> None:
    asof = date(2026, 11, 25)
    close_utc, _ = us_close_and_cutoff(asof)
    last_rep = date(2026, 9, 30)

    usd_rows = _make_8q_rows("REF.US", last_rep, currency="USD", scale=1.0)
    twd_rows = _make_8q_rows("TSM.US", last_rep, currency="TWD", scale=32.5)
    eur_rows = _make_8q_rows("ASML.US", last_rep, currency="EUR", scale=0.92)
    blank_rows = _make_8q_rows("BAD.US", last_rep, currency="   ", scale=1.0)

    parsed = _parse_sec_reports_v2([*usd_rows, *twd_rows, *eur_rows, *blank_rows])
    assert len(parsed["TSM.US"]) == 8
    assert all(r["reported_currency"] == "TWD" for r in parsed["TSM.US"])
    assert len(parsed["ASML.US"]) == 8
    assert all(r["reported_currency"] == "EUR" for r in parsed["ASML.US"])
    assert "BAD.US" not in parsed

    f_usd = _compute_pit_ttm_fundamentals(parsed["REF.US"], asof, close_utc)
    f_twd = _compute_pit_ttm_fundamentals(parsed["TSM.US"], asof, close_utc)
    f_eur = _compute_pit_ttm_fundamentals(parsed["ASML.US"], asof, close_utc)

    assert f_usd["pit_ttm_quality_pass"] == 1.0
    assert f_twd["pit_ttm_quality_pass"] == 1.0
    assert f_eur["pit_ttm_quality_pass"] == 1.0
    for key in (
        "pit_ttm_gp_ta",
        "pit_ttm_ocf_ta",
        "pit_ttm_accruals_q",
        "pit_margin_stability",
        "pit_eq_ta_safety",
        "pit_ttm_gp_yoy",
        "pit_ttm_margin_chg",
    ):
        assert f_usd[key] is not None
        assert f_twd[key] == pytest.approx(f_usd[key], rel=1e-12, abs=1e-12)
        assert f_eur[key] == pytest.approx(f_usd[key], rel=1e-12, abs=1e-12)


def test_d3_mixed_currency_in_last4_and_prev4_rejected_safely() -> None:
    asof = date(2026, 11, 25)
    close_utc, _ = us_close_and_cutoff(asof)
    last_rep = date(2026, 9, 30)

    # Case 1: Mixed currency inside trailing 4Q (`last4`) -> quality gate stays None
    mixed_last4 = _make_8q_rows(
        "MIX4.US",
        last_rep,
        currencies_by_idx=["USD", "USD", "USD", "USD", "USD", "EUR", "USD", "USD"],
    )
    parsed_l4 = _parse_sec_reports_v2(mixed_last4)
    f_l4 = _compute_pit_ttm_fundamentals(parsed_l4["MIX4.US"], asof, close_utc)
    assert f_l4["pit_ttm_quality_pass"] is None
    assert f_l4["pit_ttm_gp_ta"] is None
    assert f_l4["pit_ttm_ocf_ta"] is None
    assert f_l4["pit_ttm_accruals_q"] is None
    assert f_l4["pit_margin_stability"] is None
    assert f_l4["pit_ttm_gp_yoy"] is None
    assert f_l4["pit_ttm_margin_chg"] is None
    # Single-filing ratio from cur_rep itself remains well-defined
    assert f_l4["pit_eq_ta_safety"] is not None

    # Case 2: Uniform EUR in last4, USD in prev4 -> last4 TTM allowed, prev4/tail8 blocked
    mixed_prev4 = _make_8q_rows(
        "MIX8.US",
        last_rep,
        currencies_by_idx=["USD", "USD", "USD", "USD", "EUR", "EUR", "EUR", "EUR"],
    )
    parsed_p4 = _parse_sec_reports_v2(mixed_prev4)
    f_p4 = _compute_pit_ttm_fundamentals(parsed_p4["MIX8.US"], asof, close_utc)
    assert f_p4["pit_ttm_quality_pass"] == 1.0
    assert f_p4["pit_ttm_gp_ta"] is not None
    assert f_p4["pit_ttm_ocf_ta"] is not None
    assert f_p4["pit_ttm_gp_yoy"] is None
    assert f_p4["pit_ttm_margin_chg"] is None
    assert f_p4["pit_margin_stability"] is None

    # Case 3: 5-quarter window (`elif prior is not None`) with prior in USD and last4 in EUR
    parsed_5q = _parse_sec_reports_v2(mixed_prev4[3:])
    f_5q = _compute_pit_ttm_fundamentals(parsed_5q["MIX8.US"], asof, close_utc)
    assert f_5q["pit_ttm_quality_pass"] == 1.0
    assert f_5q["pit_ttm_gp_yoy"] is None
    assert f_5q["pit_ttm_margin_chg"] is None
    assert f_5q["pit_margin_stability"] is None


def test_d3_non_usd_adr_end_to_end_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    syms = ("TSM.US", "ASML.US", "AAPL.US", "MSFT.US")
    monkeypatch.setattr(us_quality_mom, "US_EQUITY_STOCKS", syms)
    monkeypatch.setattr(
        us_quality_mom,
        "US_SECTOR_BY_SYMBOL",
        {
            "TSM.US": "semiconductors",
            "ASML.US": "semiconductors",
            "AAPL.US": "software_hardware",
            "MSFT.US": "software_hardware",
        },
    )
    sessions = _make_weekdays(date(2025, 1, 2), 280)
    asof = sessions[-1]
    eod = {
        "SPY.US": _make_bars(sessions, base_px=500.0, daily_growth=0.0002, wave=0.002, phase=0.0, freq=0.41),
        "SHY.US": _make_bars(sessions, base_px=82.0, daily_growth=0.0001, wave=0.0001, phase=0.5, freq=0.31),
        "TSM.US": _make_bars(sessions, base_px=150.0, daily_growth=0.0022, wave=0.003, phase=1.3, freq=0.73),
        "ASML.US": _make_bars(sessions, base_px=800.0, daily_growth=0.0020, wave=0.003, phase=2.7, freq=0.89),
        "AAPL.US": _make_bars(sessions, base_px=200.0, daily_growth=0.0014, wave=0.003, phase=4.1, freq=1.07),
        "MSFT.US": _make_bars(sessions, base_px=400.0, daily_growth=0.0013, wave=0.003, phase=5.5, freq=1.23),
    }
    last_rep = asof - timedelta(days=50)
    fund_rows = [
        *_make_8q_rows("TSM.US", last_rep, currency="TWD", scale=32.5),
        *_make_8q_rows("ASML.US", last_rep, currency="EUR", scale=0.92),
        *_make_8q_rows("AAPL.US", last_rep, currency="USD", scale=1.0),
        *_make_8q_rows("MSFT.US", last_rep, currency="USD", scale=1.0),
    ]
    w, diag = compute_us_sqm_v2_targets(asof, eod, fund_rows)
    assert diag["pit_eligible_count"] == 4
    assert "TSM.US" in w and "ASML.US" in w
    assert diag["data_health_warnings"] == []


# ---------------------------------------------------------------------------
# Staleness & data-health visibility diagnostics
# ---------------------------------------------------------------------------
def test_staleness_and_missing_fundamentals_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    syms = tuple(US_EQUITY_STOCKS[:12])
    monkeypatch.setattr(us_quality_mom, "US_EQUITY_STOCKS", syms)
    sessions = _make_weekdays(date(2025, 1, 2), 260)
    asof = sessions[-1]
    eod: dict[str, list[UsBarRecord]] = {
        "SPY.US": _make_bars(sessions, base_px=500.0, daily_growth=0.0002, wave=0.002),
        "SHY.US": _make_bars(sessions, base_px=82.0, daily_growth=0.0001, wave=0.0001),
    }
    fund_rows: list[dict[str, Any]] = []
    for i, sym in enumerate(syms):
        eod[sym] = _make_bars(sessions, base_px=100.0 + i * 5.0, daily_growth=0.0012, wave=0.003)
        if i in (0, 1, 2):
            # Stale: report_date strictly older than FINANCIAL_TTL_DAYS (181d+)
            fund_rows.extend(_make_8q_rows(sym, asof - timedelta(days=FINANCIAL_TTL_DAYS + 10)))
        elif i == 3:
            # Missing: only a future filing not yet visible as of `asof`
            future_rep = asof - timedelta(days=10)
            future_file = asof + timedelta(days=5)
            fund_rows.append(_make_quarter_row(sym, 2026, 3, future_rep, future_file))
        elif i == 4:
            # Boundary fresh: exact FINANCIAL_TTL_DAYS (180d) must NOT be flagged stale
            fund_rows.extend(_make_8q_rows(sym, asof - timedelta(days=FINANCIAL_TTL_DAYS)))
        else:
            fund_rows.extend(_make_8q_rows(sym, asof - timedelta(days=45)))

    _, diag = compute_us_sqm_v2_targets(asof, eod, fund_rows)
    assert diag["stale_fundamentals_symbols"] == sorted(syms[:3])
    assert diag["missing_fundamentals_symbols"] == [syms[3]]
    assert syms[4] not in diag["stale_fundamentals_symbols"]
    assert diag["pit_eligible_count"] == 8  # 12 - 3 stale - 1 missing (< 12 - 3 = 9)
    warnings = diag["data_health_warnings"]
    assert any("Stale fundamentals" in msg and syms[0] in msg for msg in warnings)
    assert any("Missing visible fundamentals" in msg and syms[3] in msg for msg in warnings)
    assert any("Low PIT fundamental eligibility" in msg for msg in warnings)


# ---------------------------------------------------------------------------
# D4: `_simulate_single_market_sleeve` raises ValueError instead of swallowing
# ---------------------------------------------------------------------------
def test_d4_simulate_single_market_sleeve_propagates_value_error() -> None:
    sessions = _make_weekdays(date(2026, 1, 5), 10)
    price_map = {
        "SPY.US": {d: (500.0, 501.0) for d in sessions},
        "SHY.US": {d: (82.0, 82.0) for d in sessions},
    }
    fail_date = sessions[4]
    week_ends = frozenset({fail_date})

    def _broken_eval(
        d: date, actual_w: dict[str, float], is_cold: bool
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        if d == fail_date:
            raise ValueError("simulated alignment corruption")
        return {"SPY.US": Decimal("0.50000000"), "SHY.US": Decimal("0.47500000")}, {}

    with pytest.raises(
        ValueError,
        match=rf"Sleeve replay evaluation failed on {fail_date.isoformat()}: simulated alignment corruption",
    ) as exc_info:
        _simulate_single_market_sleeve(
            sessions,
            0,
            week_ends,
            price_map,
            "SHY.US",
            0.0001,
            _broken_eval,
        )
    assert isinstance(exc_info.value.__cause__, ValueError)
    # Sanity: module retains exact exported function signature
    assert portfolio_alloc._simulate_single_market_sleeve is _simulate_single_market_sleeve


# ---------------------------------------------------------------------------
# Exact baseline parity on frozen 48-stock aligned USD cache (2026-11-13)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not HAS_TM_US_CACHE, reason="Frozen TradeMaster US cache not present")
def test_baseline_48_stock_exact_parity_and_stale_visibility() -> None:
    asof = date(2026, 11, 13)
    us_data = load_us_dataset_from_cache(TM_US_CACHE_DIR, max_date=asof)
    w_sqm, diag_sqm = compute_us_sqm_v2_targets(
        asof, us_data.eod_by_symbol, us_data.fundamentals_rows
    )
    assert w_sqm == {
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
    assert diag_sqm["pit_eligible_count"] == 42
    assert diag_sqm["stale_fundamentals_symbols"] == [
        "CRM.US",
        "NVDA.US",
        "TJX.US",
        "WMT.US",
    ]
    assert diag_sqm["missing_fundamentals_symbols"] == []
    assert diag_sqm["suffix_aligned_symbols"] == []
    assert diag_sqm["missing_on_asof_symbols"] == []
    assert diag_sqm["excluded_alignment_symbols"] == []
    assert any("NVDA.US" in msg for msg in diag_sqm["data_health_warnings"])

    spy_dates = [b.session for b in us_data.eod_by_symbol["SPY.US"]]
    curve = compute_us_sqm_v2_daily_curve(
        us_data.eod_by_symbol,
        us_data.fundamentals_rows,
        start_date=spy_dates[-40],
        end_date=asof,
    )
    assert curve["navs"][-1] == 1.0880237755404403
    assert curve["final_weights"] == {
        "AAPL.US": Decimal("0.08376032"),
        "ABBV.US": Decimal("0.10718071"),
        "CVX.US": Decimal("0.10009185"),
        "JNJ.US": Decimal("0.10181633"),
        "KO.US": Decimal("0.11489549"),
        "MA.US": Decimal("0.08235183"),
        "MSFT.US": Decimal("0.06950124"),
        "PM.US": Decimal("0.09188607"),
        "V.US": Decimal("0.12706519"),
        "XOM.US": Decimal("0.09645097"),
    }
    assert curve["suffix_aligned_symbols"] == []
    assert curve["missing_on_asof_symbols"] == []
