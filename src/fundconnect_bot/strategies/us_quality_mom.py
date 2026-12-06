"""Standalone implementations of US Sector Quality-Momentum (`v1` legacy + `v2_accruals`)."""

from __future__ import annotations

import itertools
import math
import statistics
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any, Literal

from ..config import US_EQUITY_STOCKS, US_SECTOR_BY_SYMBOL
from ..data.calendars import (
    next_market_session,
    parse_sec_available_utc,
    us_close_and_cutoff,
    week_end_sessions,
)
from ..data.indexone import UsBarRecord

WEIGHT_QUANT = Decimal("0.00000001")
INVESTED_BUDGET = Decimal("0.97500000")
FINANCIAL_TTL_DAYS = 180


def _q_weight(val: float | Decimal) -> Decimal:
    d = val if isinstance(val, Decimal) else Decimal(f"{val:.10f}")
    if d <= 0:
        return Decimal(0)
    return d.quantize(WEIGHT_QUANT, rounding=ROUND_DOWN)


def _compute_log_vol(closes: Sequence[float], window: int) -> float | None:
    if len(closes) < window + 1:
        return None
    sub = closes[-(window + 1) :]
    log_rets = [math.log(b / a) for a, b in itertools.pairwise(sub)]
    return statistics.stdev(log_rets) * math.sqrt(252.0)


def _compute_residual_mom(
    stock_rets: Sequence[float],
    mkt_rets: Sequence[float],
    rf_rets: Sequence[float],
    window: int,
    skip: int,
) -> float | None:
    """Blitz, Huij & Martens (2011) idiosyncratic residual momentum skipping short-term reversal."""
    if len(stock_rets) < window or len(mkt_rets) < window or len(rf_rets) < window:
        return None
    y = [sr - rr for sr, rr in zip(stock_rets[-window:], rf_rets[-window:], strict=True)]
    x = [mr - rr for mr, rr in zip(mkt_rets[-window:], rf_rets[-window:], strict=True)]
    mean_x = statistics.fmean(x)
    mean_y = statistics.fmean(y)
    var_x = sum((xi - mean_x) ** 2 for xi in x)
    if var_x <= 1e-12:
        beta = 0.0
    else:
        cov_xy = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y, strict=True))
        beta = cov_xy / var_x
    res = [yi - beta * xi for xi, yi in zip(x, y, strict=True)]
    eval_res = res[:-skip] if skip > 0 else res
    if len(eval_res) < 10:
        return None
    denom = math.sqrt(sum(e * e for e in eval_res))
    if denom <= 1e-12:
        return None
    return sum(eval_res) / denom


def _winsorized_zscores(raw_map: Mapping[str, float]) -> dict[str, float]:
    if len(raw_map) < 3:
        return dict.fromkeys(raw_map, 0.0)
    vals = list(raw_map.values())
    med = statistics.median(vals)
    mad = statistics.median(abs(v - med) for v in vals)
    scale = max(mad * 1.4826, statistics.stdev(vals), 1e-8)
    clipped = {k: max(-3.0, min(3.0, (v - med) / scale)) for k, v in raw_map.items()}
    mean_c = statistics.fmean(clipped.values())
    sd_c = statistics.stdev(clipped.values()) if len(clipped) > 1 else 1.0
    if sd_c <= 1e-8:
        return dict.fromkeys(raw_map, 0.0)
    return {k: (v - mean_c) / sd_c for k, v in clipped.items()}


def compute_us_sqm_targets(
    asof_date: date,
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    fundamentals_rows: Sequence[Mapping[str, Any]],
    *,
    held_stocks: frozenset[str] = frozenset(),
    top_n: int = 10,
    sector_cap: int = 2,
    single_name_cap: float = 0.12,
    retention_bonus: float = 0.20,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute `us_sector_quality_mom_v1` sleeve weights as of `asof_date` close."""
    close_utc, _ = us_close_and_cutoff(asof_date)

    spy_bars = [b for b in eod_by_symbol["SPY.US"] if b.session <= asof_date]
    shy_bars = [b for b in eod_by_symbol["SHY.US"] if b.session <= asof_date]
    if not spy_bars or spy_bars[-1].session != asof_date:
        raise ValueError(f"SPY.US lacks EOD bar on {asof_date}")
    hist_dates = [b.session for b in spy_bars]
    spy_closes = [b.adj_close for b in spy_bars]
    shy_closes = [b.adj_close for b in shy_bars]
    spy_rets = [b / a - 1.0 for a, b in itertools.pairwise(spy_closes)]
    shy_rets = [b / a - 1.0 for a, b in itertools.pairwise(shy_closes)]

    # Parse strict SEC EDGAR PIT quarterly reports
    sec_reports_by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in fundamentals_rows:
        sym = str(r.get("mapped_symbol") or r.get("symbol") or "")
        cik = r.get("cik")
        period = str(r.get("period") or "").upper()
        ccy = str(r.get("reportedCurrency") or "").upper()
        if not cik or str(cik).strip() == "" or period not in {"Q1", "Q2", "Q3", "Q4"} or ccy != "USD":
            continue
        avail_utc, rep_date, _ = parse_sec_available_utc(r)
        if avail_utc >= close_utc:
            continue
        sec_reports_by_sym[sym].append(
            {
                "fiscal_year": int(r["fiscalYear"]),
                "quarter": int(period[-1]),
                "report_date": rep_date,
                "available_utc": avail_utc,
                "revenue": float(r["revenue"]) if r.get("revenue") is not None else None,
                "gross_profit": float(r["grossProfit"]) if r.get("grossProfit") is not None else None,
                "operating_income": float(r["operatingIncome"])
                if r.get("operatingIncome") is not None
                else None,
                "net_income": float(r["netIncome"]) if r.get("netIncome") is not None else None,
                "total_assets": float(r["totalAssets"]) if r.get("totalAssets") is not None else None,
                "operating_cash_flow": float(r["operatingCashFlow"])
                if r.get("operatingCashFlow") is not None
                else None,
            }
        )
    for rep_list in sec_reports_by_sym.values():
        rep_list.sort(key=lambda x: (x["available_utc"], x["fiscal_year"], x["quarter"]))

    sma100: dict[str, float | None] = {}
    sma200: dict[str, float | None] = {}
    v10: dict[str, float | None] = {}
    v20: dict[str, float | None] = {}
    v60: dict[str, float | None] = {}
    rm63: dict[str, float | None] = {}
    rm21: dict[str, float | None] = {}
    raw_vam: dict[str, float | None] = {}
    qual_pass: dict[str, float | None] = {}
    prof_map: dict[str, float | None] = {}
    growth_map: dict[str, float | None] = {}
    active_equities: list[str] = []

    for sym in ("SPY.US", "SHY.US", *US_EQUITY_STOCKS):
        bars = [b for b in eod_by_symbol.get(sym, ()) if b.session <= asof_date]
        if not bars or bars[-1].session != asof_date:
            continue
        if [b.session for b in bars] != hist_dates:
            raise ValueError(f"{sym} history sessions do not align with SPY.US through {asof_date}")
        closes = [b.adj_close for b in bars]
        c = closes[-1]
        n_h = len(closes)
        v10[sym] = _compute_log_vol(closes, 10)
        v20[sym] = _compute_log_vol(closes, 20)
        v60[sym] = _compute_log_vol(closes, 60)
        sma100[sym] = c / statistics.fmean(closes[-100:]) - 1.0 if n_h >= 100 else None
        sma200[sym] = c / statistics.fmean(closes[-200:]) - 1.0 if n_h >= 200 else None
        if sym in {"SPY.US", "SHY.US"}:
            continue

        active_equities.append(sym)
        rets = [b / a - 1.0 for a, b in itertools.pairwise(closes)]
        rm63[sym] = _compute_residual_mom(rets, spy_rets, shy_rets, 63, 5)
        rm21[sym] = _compute_residual_mom(rets, spy_rets, shy_rets, 21, 3)
        raw_vam[sym] = (
            0.5
            * ((closes[-6] / closes[-27] - 1.0) + (closes[-6] / closes[-69] - 1.0))
            / max(v20[sym] or 0.15, 0.10)
            if n_h >= 69
            else None
        )

        vis = sec_reports_by_sym.get(sym, [])
        if vis:
            by_yq: dict[tuple[int, int], dict[str, Any]] = {}
            for rep in vis:
                by_yq[(rep["fiscal_year"], rep["quarter"])] = rep
            cur_rep = max(by_yq.values(), key=lambda r: (r["fiscal_year"], r["quarter"]))
            age_days = (asof_date - cur_rep["report_date"]).days
            if age_days <= FINANCIAL_TTL_DAYS:
                ocf = cur_rep["operating_cash_flow"]
                gp = cur_rep["gross_profit"]
                op = cur_rep["operating_income"]
                ni = cur_rep["net_income"]
                ta = cur_rep["total_assets"]
                rev = cur_rep["revenue"]
                pos_ocf = ocf is not None and ocf > 0.0
                pos_earn = any(x is not None and x > 0.0 for x in (op, gp, ni))
                qual_pass[sym] = 1.0 if (pos_ocf and pos_earn) else 0.0
                if ta is not None and ta > 0.0:
                    gp_ta = (gp / ta) if gp is not None else ((op or ni or 0.0) / ta)
                    ocf_ta = (ocf / ta) if ocf is not None else 0.0
                    prof_map[sym] = gp_ta + ocf_ta
                prior = by_yq.get((cur_rep["fiscal_year"] - 1, cur_rep["quarter"]))
                if (
                    prior is not None
                    and rev is not None
                    and rev > 0.0
                    and prior["revenue"] is not None
                    and prior["revenue"] > 0.0
                ):
                    rev_yoy = rev / prior["revenue"] - 1.0
                    cur_margin = (op if op is not None else (gp or ni or 0.0)) / rev
                    prv_margin = (
                        (
                            prior["operating_income"]
                            if prior["operating_income"] is not None
                            else (prior["gross_profit"] or prior["net_income"] or 0.0)
                        )
                        / prior["revenue"]
                    )
                    growth_map[sym] = 0.5 * rev_yoy + 2.0 * (cur_margin - prv_margin)

    above_100_flags = [1.0 if ((sma100.get(s) or -1.0) > 0.0) else 0.0 for s in active_equities]
    breadth_100 = statistics.fmean(above_100_flags) if above_100_flags else 0.0

    pit_eligible: list[str] = []
    mom_raw_scores: dict[str, float] = {}
    prof_raw_scores: dict[str, float] = {}
    growth_raw_scores: dict[str, float] = {}

    for sym in active_equities:
        if qual_pass.get(sym) != 1.0:
            continue
        r63_v = rm63.get(sym)
        r21_v = rm21.get(sym)
        vam_v = raw_vam.get(sym)
        s100_v = sma100.get(sym)
        if r63_v is None or r21_v is None or vam_v is None or s100_v is None:
            continue
        pit_eligible.append(sym)
        mom_raw_scores[sym] = 0.50 * r63_v + 0.30 * r21_v + 0.20 * vam_v
        if prof_map.get(sym) is not None:
            prof_raw_scores[sym] = float(prof_map[sym])  # type: ignore[arg-type]
        if growth_map.get(sym) is not None:
            growth_raw_scores[sym] = float(growth_map[sym])  # type: ignore[arg-type]

    z_mom = _winsorized_zscores(mom_raw_scores)
    z_prof = _winsorized_zscores(prof_raw_scores)
    z_growth = _winsorized_zscores(growth_raw_scores)

    candidates: list[tuple[float, str]] = []
    for sym in pit_eligible:
        s100_v = sma100[sym]
        s200_v = sma200.get(sym)
        assert s100_v is not None
        if s100_v <= -0.02 and (s200_v is None or s200_v <= 0.0):
            continue
        if mom_raw_scores[sym] <= 0.0:
            continue
        fund_z = 0.55 * z_prof.get(sym, 0.0) + 0.45 * z_growth.get(sym, 0.0)
        bonus = retention_bonus if sym in held_stocks else 0.0
        composite = 0.72 * z_mom[sym] + 0.28 * fund_z + bonus
        candidates.append((composite, sym))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    selected: list[str] = []
    sec_counts: Counter[str] = Counter()
    for _, sym in candidates:
        sec = US_SECTOR_BY_SYMBOL[sym]
        if sec_counts[sec] >= sector_cap:
            continue
        selected.append(sym)
        sec_counts[sec] += 1
        if len(selected) >= top_n:
            break

    spy_s100 = sma100.get("SPY.US") or 0.0
    spy_s200 = sma200.get("SPY.US") or 0.0
    spy_v10 = v10.get("SPY.US") or 0.14
    spy_v20 = v20.get("SPY.US") or 0.14
    spy_v60 = v60.get("SPY.US") or 0.14

    risk_scale = 1.0
    if spy_s100 < 0.0 and spy_v10 > 1.25 * spy_v60:
        risk_scale *= min(0.65, 0.14 / max(spy_v20, 0.10))
    elif spy_v20 > 0.20:
        risk_scale *= min(1.0, 0.18 / spy_v20)

    if spy_s200 < 0.0 and breadth_100 < 0.45:
        risk_scale *= max(0.35, breadth_100 / 0.55)
    elif breadth_100 < 0.40:
        risk_scale *= max(0.50, breadth_100 / 0.50)

    equity_budget = float(INVESTED_BUDGET) * min(1.0, max(0.0, risk_scale))
    raw_weights: dict[str, float] = {}
    if selected and equity_budget > 0.01:
        inv_vols = {sym: 1.0 / max(v20.get(sym) or 0.20, 0.12) for sym in selected}
        inv_sum = sum(inv_vols.values())
        for sym in selected:
            w = equity_budget * (inv_vols[sym] / inv_sum)
            raw_weights[sym] = min(single_name_cap, w)

    eq_used = sum(raw_weights.values())
    shy_weight = max(0.0, float(INVESTED_BUDGET) - eq_used)
    if shy_weight >= 0.005:
        raw_weights["SHY.US"] = shy_weight

    quantized: dict[str, Decimal] = {}
    for sym in sorted(raw_weights):
        qw = _q_weight(raw_weights[sym])
        if qw > 0:
            quantized[sym] = qw
    total_q = sum(quantized.values(), Decimal(0))
    if total_q > INVESTED_BUDGET:
        excess = total_q - INVESTED_BUDGET
        largest = max(quantized, key=lambda k: quantized[k])
        quantized[largest] = quantized[largest] - excess

    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "pit_eligible_count": len(pit_eligible),
        "selected_count": len(selected),
        "selected": selected,
        "sectors": dict(sec_counts),
        "breadth_100": round(breadth_100, 4),
        "risk_scale": round(risk_scale, 4),
        "shy_weight": float(quantized.get("SHY.US", Decimal(0))),
    }
    return quantized, diagnostics


# ---------------------------------------------------------------------------
# Track 3 Winner 1: `winner1_us_sqm_v2_accruals_1w`
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UsSqmV2Config:
    """Configuration for `winner1_us_sqm_v2_accruals_1w` (Track 3 Winner 1)."""

    mom_mode: Literal["res_fip_52w", "res_fip_52w_clean", "res_med", "res_126_252"] = "res_fip_52w"
    fip_weight: float = 0.35
    quality_mode: Literal["ttm_qmj_accruals", "ttm_qmj"] = "ttm_qmj_accruals"
    quality_weight: float = 0.28
    trend_gate: Literal["mom_only", "baseline", "sma200_or_mom", "soft"] = "mom_only"
    risk_mode: Literal["bsc_dm_smooth", "mb_dvol", "no_overlay"] = "bsc_dm_smooth"
    target_vol: float = 0.18
    breadth_pivot: float = 0.45
    min_equity_scale: float = 0.15
    stock_vol_mode: Literal["v60", "v20", "dv60", "equal"] = "v60"
    renormalize_cap: bool = False
    top_n: int = 10
    hold_rank_limit: int = 16
    retention_bonus: float = 0.20
    sector_cap: int = 2
    single_name_cap: float = 0.12
    drift_band: float = 0.025
    budget_band: float = 0.04


_DEFAULT_SQM_V2_CONFIG = UsSqmV2Config()


def _compute_downside_ret_vol(rets: Sequence[float], window: int) -> float | None:
    """Annualized downside semivolatility sqrt(252 * mean(min(r, 0)^2))."""
    if len(rets) < window:
        return None
    sub = rets[-window:]
    return math.sqrt(statistics.fmean(min(0.0, r) ** 2 for r in sub)) * math.sqrt(252.0)


def _compute_stable_residual_stats(
    stock_rets: Sequence[float],
    mkt_rets: Sequence[float],
    rf_rets: Sequence[float],
    *,
    mom_window: int,
    skip: int,
    beta_window: int = 126,
) -> tuple[float | None, float | None, float | None]:
    """Blitz-Huij-Martens (2011) residual momentum & Da-Gurun-Warachka (2014) residual FIP."""
    n_avail = min(len(stock_rets), len(mkt_rets), len(rf_rets))
    if n_avail < mom_window:
        return None, None, None
    b_win = min(n_avail, max(beta_window, mom_window))
    bx = [mr - rr for mr, rr in zip(mkt_rets[-b_win:], rf_rets[-b_win:], strict=True)]
    by = [sr - rr for sr, rr in zip(stock_rets[-b_win:], rf_rets[-b_win:], strict=True)]
    mean_x = statistics.fmean(bx)
    mean_y = statistics.fmean(by)
    var_x = sum((xi - mean_x) ** 2 for xi in bx)
    if var_x <= 1e-12:
        beta = 0.0
    else:
        cov_xy = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(bx, by, strict=True))
        beta = cov_xy / var_x

    x_m = bx[-mom_window:]
    y_m = by[-mom_window:]
    res = [yi - beta * xi for xi, yi in zip(x_m, y_m, strict=True)]
    eval_res = res[:-skip] if skip > 0 else res
    n_e = len(eval_res)
    if n_e < 15:
        return None, None, beta

    cum_res = sum(eval_res)
    sd_res = statistics.stdev(eval_res)
    res_sharpe = 0.0 if sd_res <= 1e-12 else cum_res / (sd_res * math.sqrt(n_e))

    pos_frac = sum(1 for e in eval_res if e > 0.0) / n_e
    neg_frac = sum(1 for e in eval_res if e < 0.0) / n_e
    sgn = 1.0 if cum_res > 0.0 else (-1.0 if cum_res < 0.0 else 0.0)
    res_fip = sgn * (pos_frac - neg_frac)
    return res_sharpe, res_fip, beta


def _compute_fip_total(
    closes: Sequence[float],
    rets: Sequence[float],
    *,
    window: int,
    skip: int,
) -> tuple[float | None, float | None]:
    """Da, Gurun & Warachka (2014) total-return PRET and FIP continuity score."""
    if len(closes) < window + 1 or len(rets) < window:
        return None, None
    end_idx = -(skip + 1) if skip > 0 else -1
    start_idx = -(window + 1)
    pret = closes[end_idx] / closes[start_idx] - 1.0
    eval_rets = rets[-window:-skip] if skip > 0 else rets[-window:]
    n_e = len(eval_rets)
    if n_e < 15:
        return None, None
    pos_frac = sum(1 for r in eval_rets if r > 0.0) / n_e
    neg_frac = sum(1 for r in eval_rets if r < 0.0) / n_e
    sgn = 1.0 if pret > 0.0 else (-1.0 if pret < 0.0 else 0.0)
    fip_cont = sgn * (pos_frac - neg_frac)
    return pret, fip_cont


def _waterfill_capped_weights(
    raw_scores: Mapping[str, float],
    budget: float,
    single_cap: float,
) -> dict[str, float]:
    """Iterative water-filling so single-name caps redistribute weight without leaking cash."""
    if not raw_scores or budget <= 1e-9:
        return {}
    remaining = dict(raw_scores)
    fixed: dict[str, float] = {}
    rem_budget = budget
    while remaining:
        total_s = sum(remaining.values())
        if total_s <= 1e-12 or rem_budget <= 1e-12:
            break
        over = [k for k, v in remaining.items() if rem_budget * (v / total_s) > single_cap + 1e-12]
        if not over:
            for k, v in remaining.items():
                fixed[k] = rem_budget * (v / total_s)
            break
        for k in over:
            fixed[k] = single_cap
            rem_budget -= single_cap
            del remaining[k]
        if rem_budget <= 1e-12:
            break
    return fixed


def _normalize_currency(raw: Any) -> str:
    """Return stripped uppercase currency code, or empty string when missing/invalid."""
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        return ""
    ccy = str(raw).strip().upper()
    if ccy in {"", "NONE", "NULL", "NAN"}:
        return ""
    return ccy


def _report_currency(rep: Mapping[str, Any]) -> str:
    """Extract normalized reporting currency from a parsed SEC filing dict."""
    raw = rep.get("reported_currency") if "reported_currency" in rep else rep.get("reportedCurrency")
    return _normalize_currency(raw)


def _parse_sec_reports_v2(
    fundamentals_rows: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Parse strict SEC EDGAR Q1..Q4 quarterly filings in any non-empty `reportedCurrency`.

    All `us_sqm_v2` fundamental metrics are dimensionless ratios; uniform currency across
    each stock's trailing 4Q / 8Q calculation window is enforced in `_compute_pit_ttm_fundamentals`.
    """
    sec_reports_by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in fundamentals_rows:
        sym = str(r.get("mapped_symbol") or r.get("symbol") or "")
        cik = r.get("cik")
        period = str(r.get("period") or "").upper()
        ccy = _normalize_currency(r.get("reportedCurrency"))
        if not cik or str(cik).strip() == "" or period not in {"Q1", "Q2", "Q3", "Q4"} or not ccy:
            continue
        avail_utc, rep_date, _ = parse_sec_available_utc(r)
        sec_reports_by_sym[sym].append(
            {
                "fiscal_year": int(r["fiscalYear"]),
                "quarter": int(period[-1]),
                "report_date": rep_date,
                "available_utc": avail_utc,
                "reported_currency": ccy,
                "revenue": float(r["revenue"]) if r.get("revenue") is not None else None,
                "gross_profit": float(r["grossProfit"]) if r.get("grossProfit") is not None else None,
                "operating_income": (
                    float(r["operatingIncome"]) if r.get("operatingIncome") is not None else None
                ),
                "net_income": float(r["netIncome"]) if r.get("netIncome") is not None else None,
                "total_assets": float(r["totalAssets"]) if r.get("totalAssets") is not None else None,
                "total_equity": (
                    float(r["totalStockholdersEquity"])
                    if r.get("totalStockholdersEquity") is not None
                    else None
                ),
                "operating_cash_flow": (
                    float(r["operatingCashFlow"]) if r.get("operatingCashFlow") is not None else None
                ),
                "free_cash_flow": (
                    float(r["freeCashFlow"]) if r.get("freeCashFlow") is not None else None
                ),
            }
        )
    for rep_list in sec_reports_by_sym.values():
        rep_list.sort(key=lambda x: (x["available_utc"], x["fiscal_year"], x["quarter"]))
    return sec_reports_by_sym


def _compute_pit_ttm_fundamentals(
    reports: Sequence[Mapping[str, Any]],
    session: date,
    close_utc: datetime,
) -> dict[str, float | None]:
    """Strictly PIT TTM QMJ + Sloan cash-flow accruals (`available_utc < close_utc`, `age <= 180d`)."""
    out: dict[str, float | None] = {
        "pit_ttm_quality_pass": None,
        "pit_ttm_gp_ta": None,
        "pit_ttm_ocf_ta": None,
        "pit_ttm_accruals_q": None,
        "pit_margin_stability": None,
        "pit_eq_ta_safety": None,
        "pit_ttm_gp_yoy": None,
        "pit_ttm_margin_chg": None,
    }
    vis = [rep for rep in reports if rep["available_utc"] < close_utc]
    if not vis:
        return out

    by_yq: dict[tuple[int, int], Mapping[str, Any]] = {}
    for rep in vis:
        by_yq[(int(rep["fiscal_year"]), int(rep["quarter"]))] = rep

    sorted_yqs = sorted(by_yq.keys())
    cur_rep = by_yq[sorted_yqs[-1]]
    age_days = (session - cur_rep["report_date"]).days
    if age_days > FINANCIAL_TTL_DAYS:
        return out

    cur_ccy = _report_currency(cur_rep)
    if not cur_ccy:
        return out

    ta = cur_rep["total_assets"]
    eq = cur_rep["total_equity"]
    rev = cur_rep["revenue"]
    gp = cur_rep["gross_profit"]
    op = cur_rep["operating_income"]

    if ta is not None and ta > 0.0 and eq is not None:
        out["pit_eq_ta_safety"] = eq / ta

    last4 = [by_yq[yq] for yq in sorted_yqs[-4:]]
    if (
        len(last4) == 4
        and all(_report_currency(r) == cur_ccy for r in last4)
        and ta is not None
        and ta > 0.0
    ):
        ttm_rev = sum(r["revenue"] or 0.0 for r in last4)
        ttm_gp = sum(r["gross_profit"] or 0.0 for r in last4)
        ttm_oi = sum(r["operating_income"] or 0.0 for r in last4)
        ttm_ni = sum(r["net_income"] or 0.0 for r in last4)
        ttm_ocf = sum(r["operating_cash_flow"] or 0.0 for r in last4)

        out["pit_ttm_gp_ta"] = ttm_gp / ta
        out["pit_ttm_ocf_ta"] = ttm_ocf / ta
        out["pit_ttm_accruals_q"] = (ttm_ocf - ttm_ni) / ta
        out["pit_ttm_quality_pass"] = (
            1.0 if (ttm_ocf > 0.0 and ttm_oi > 0.0 and ttm_gp > 0.0) else 0.0
        )

        tail8 = [by_yq[yq] for yq in sorted_yqs[-8:]]
        if all(_report_currency(r) == cur_ccy for r in tail8):
            q_margins = [
                float(r["operating_income"]) / float(r["revenue"])
                for r in tail8
                if r["operating_income"] is not None
                and r["revenue"] is not None
                and r["revenue"] > 0.0
            ]
            if len(q_margins) >= 4:
                out["pit_margin_stability"] = -statistics.stdev(q_margins)

        prior = by_yq.get((int(cur_rep["fiscal_year"]) - 1, int(cur_rep["quarter"])))
        if len(sorted_yqs) >= 8:
            prev4 = [by_yq[yq] for yq in sorted_yqs[-8:-4]]
            if all(_report_currency(r) == cur_ccy for r in prev4):
                prev_rev = sum(r["revenue"] or 0.0 for r in prev4)
                prev_gp = sum(r["gross_profit"] or 0.0 for r in prev4)
                prev_oi = sum(r["operating_income"] or 0.0 for r in prev4)
                if prev_gp > 0.0:
                    out["pit_ttm_gp_yoy"] = max(-1.0, min(3.0, ttm_gp / prev_gp - 1.0))
                if ttm_rev > 0.0 and prev_rev > 0.0:
                    out["pit_ttm_margin_chg"] = (ttm_oi / ttm_rev) - (prev_oi / prev_rev)
        elif (
            prior is not None
            and _report_currency(prior) == cur_ccy
            and prior["revenue"] is not None
            and prior["revenue"] > 0.0
            and rev is not None
            and rev > 0.0
        ):
            if prior["gross_profit"] is not None and prior["gross_profit"] > 0.0 and gp is not None:
                out["pit_ttm_gp_yoy"] = max(-1.0, min(3.0, gp / prior["gross_profit"] - 1.0))
            cur_m = (op or 0.0) / rev
            prv_m = (prior["operating_income"] or 0.0) / prior["revenue"]
            out["pit_ttm_margin_chg"] = cur_m - prv_m

    return out


def _compute_mom_basket_rets_aligned(
    active_equities: Sequence[str],
    closes_by_sym: Mapping[str, Sequence[float]],
    rets_by_sym: Mapping[str, Sequence[float]],
    start_t: int,
    end_t: int,
    start_idx_by_sym: Mapping[str, int] | None = None,
) -> list[float | None]:
    """Compute strictly causal lagged `t-5` top-10 momentum-basket daily returns per index `t`.

    Supports suffix-aligned equities whose local bar index starts at `start_idx_by_sym[sym]`.
    Returns `None` at indices where no active equity has an observable return yet.
    """
    n_steps = max(0, end_t - start_t)
    if not active_equities or n_steps == 0:
        return [None] * n_steps
    offsets = start_idx_by_sym or {}
    sym_meta = [(s, offsets.get(s, 0), len(rets_by_sym[s])) for s in active_equities]
    mb_rets: list[float | None] = []
    for t in range(start_t, end_t):
        if t >= 126:
            elig_126 = [(s, lt) for s, s0, n_ret in sym_meta if 126 <= (lt := t - s0) < n_ret]
            if elig_126:
                ranked = sorted(
                    elig_126,
                    key=lambda item: (
                        closes_by_sym[item[0]][item[1] - 5]
                        / closes_by_sym[item[0]][item[1] - 126]
                        - 1.0
                    ),
                    reverse=True,
                )[:10]
                mb_rets.append(statistics.fmean(rets_by_sym[s][lt] for s, lt in ranked))
                continue
        if t >= 63:
            elig_63 = [(s, lt) for s, s0, n_ret in sym_meta if 63 <= (lt := t - s0) < n_ret]
            if elig_63:
                ranked = sorted(
                    elig_63,
                    key=lambda item: (
                        closes_by_sym[item[0]][item[1] - 5]
                        / closes_by_sym[item[0]][item[1] - 63]
                        - 1.0
                    ),
                    reverse=True,
                )[:10]
                mb_rets.append(statistics.fmean(rets_by_sym[s][lt] for s, lt in ranked))
                continue
        elig_0 = [(s, lt) for s, s0, n_ret in sym_meta if 0 <= (lt := t - s0) < n_ret]
        if elig_0:
            mb_rets.append(statistics.fmean(rets_by_sym[s][lt] for s, lt in elig_0))
        else:
            mb_rets.append(None)
    return mb_rets


def _compute_mom_basket_rets_slice(
    active_equities: Sequence[str],
    closes_by_sym: Mapping[str, Sequence[float]],
    rets_by_sym: Mapping[str, Sequence[float]],
    start_t: int,
    end_t: int,
    start_idx_by_sym: Mapping[str, int] | None = None,
) -> list[float]:
    """Compute strictly causal lagged `t-5` top-10 unmanaged momentum-basket daily returns."""
    return [
        r
        for r in _compute_mom_basket_rets_aligned(
            active_equities,
            closes_by_sym,
            rets_by_sym,
            start_t,
            end_t,
            start_idx_by_sym=start_idx_by_sym,
        )
        if r is not None
    ]


def _evaluate_sqm_v2_step(
    asof_date: date,
    active_equities: Sequence[str],
    closes_by_sym: Mapping[str, Sequence[float]],
    highs_by_sym: Mapping[str, Sequence[float]],
    rets_by_sym: Mapping[str, Sequence[float]],
    spy_rets: Sequence[float],
    shy_rets: Sequence[float],
    mb_dv20: float | None,
    mb_dv60: float | None,
    sec_reports_by_sym: Mapping[str, Sequence[Mapping[str, Any]]],
    close_utc: datetime,
    *,
    held_stocks: frozenset[str],
    actual_sleeve_weights: Mapping[str, float] | None,
    cfg: UsSqmV2Config,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Core per-session `UsSectorQualityMomV2` evaluation shared by live & daily-curve paths."""
    sma100: dict[str, float | None] = {}
    sma200: dict[str, float | None] = {}
    v20: dict[str, float | None] = {}
    v60: dict[str, float | None] = {}
    dv60: dict[str, float | None] = {}
    rm63s: dict[str, float | None] = {}
    rm126: dict[str, float | None] = {}
    rm189: dict[str, float | None] = {}
    rm252: dict[str, float | None] = {}
    rfip126: dict[str, float | None] = {}
    fip126: dict[str, float | None] = {}
    hi52: dict[str, float | None] = {}
    pit_feats_by_sym: dict[str, dict[str, float | None]] = {}

    for sym in active_equities:
        cs = closes_by_sym[sym]
        hs = highs_by_sym[sym]
        rs = rets_by_sym[sym]
        c = cs[-1]
        n_h = len(cs)
        sma100[sym] = c / statistics.fmean(cs[-100:]) - 1.0 if n_h >= 100 else None
        sma200[sym] = c / statistics.fmean(cs[-200:]) - 1.0 if n_h >= 200 else None
        v20[sym] = _compute_log_vol(cs, 20)
        v60[sym] = _compute_log_vol(cs, 60)
        dv60[sym] = _compute_downside_ret_vol(rs, 60)

        pit_f = _compute_pit_ttm_fundamentals(
            sec_reports_by_sym.get(sym, ()), asof_date, close_utc
        )
        pit_feats_by_sym[sym] = pit_f
        if pit_f["pit_ttm_quality_pass"] != 1.0:
            continue

        rm63_v, _, _ = _compute_stable_residual_stats(
            rs, spy_rets, shy_rets, mom_window=63, skip=5, beta_window=126
        )
        rm126_v, rfip126_v, _ = _compute_stable_residual_stats(
            rs, spy_rets, shy_rets, mom_window=126, skip=5, beta_window=126
        )
        rm189_v, _, _ = _compute_stable_residual_stats(
            rs, spy_rets, shy_rets, mom_window=189, skip=10, beta_window=189
        )
        rm252_v, _, _ = _compute_stable_residual_stats(
            rs, spy_rets, shy_rets, mom_window=252, skip=21, beta_window=252
        )
        _, fip126_v = _compute_fip_total(cs, rs, window=126, skip=5)
        hi_win = min(n_h, 252)
        hi_52w = max(hs[-hi_win:]) if hi_win >= 60 else None
        near_52w = (c / hi_52w) if (hi_52w is not None and hi_52w > 0.0) else None

        rm63s[sym] = rm63_v
        rm126[sym] = rm126_v
        rm189[sym] = rm189_v
        rm252[sym] = rm252_v
        rfip126[sym] = rfip126_v
        fip126[sym] = fip126_v
        hi52[sym] = near_52w

    above_100_flags = [1.0 if ((sma100.get(s) or -1.0) > 0.0) else 0.0 for s in active_equities]
    breadth_100 = statistics.fmean(above_100_flags) if above_100_flags else 0.0

    # 1. Strict SEC EDGAR PIT-TTM quality filter
    pit_eligible = [
        s for s in active_equities if pit_feats_by_sym[s]["pit_ttm_quality_pass"] == 1.0
    ]

    # 2. Pillar 1: Momentum + FIP + 52w High Anchor
    res_raw: dict[str, float] = {}
    fip_raw: dict[str, float] = {}
    hi52_raw: dict[str, float] = {}
    for s in pit_eligible:
        r63 = rm63s.get(s)
        r126 = rm126.get(s)
        r189 = rm189.get(s)
        r252 = rm252.get(s)
        if r126 is None or r63 is None:
            continue
        r_long = r252 if r252 is not None else (r189 if r189 is not None else r126)
        if cfg.mom_mode in ("res_fip_52w_clean", "res_126_252"):
            res_raw[s] = 0.50 * r126 + 0.50 * r_long
        else:
            res_raw[s] = 0.50 * r126 + 0.30 * r_long + 0.20 * r63
        rf_v = rfip126.get(s)
        f_v = fip126.get(s)
        if rf_v is not None and f_v is not None:
            fip_raw[s] = 0.50 * rf_v + 0.50 * f_v
        h_v = hi52.get(s)
        if h_v is not None:
            hi52_raw[s] = h_v

    z_res = _winsorized_zscores(res_raw)
    if cfg.mom_mode in ("res_med", "res_126_252") or not fip_raw:
        z_mom = z_res
    else:
        z_fip = _winsorized_zscores(fip_raw)
        fw = cfg.fip_weight
        if cfg.mom_mode in ("res_fip_52w", "res_fip_52w_clean") and hi52_raw:
            z_52 = _winsorized_zscores(hi52_raw)
            blended_m = {
                s: (1.0 - fw) * z_res[s]
                + 0.50 * fw * z_fip.get(s, 0.0)
                + 0.50 * fw * z_52.get(s, 0.0)
                for s in z_res
            }
        else:
            blended_m = {s: (1.0 - fw) * z_res[s] + fw * z_fip.get(s, 0.0) for s in z_res}
        z_mom = _winsorized_zscores(blended_m)

    # 3. Pillar 3: Strictly PIT TTM QMJ (+ Sloan Cash-Flow Accruals)
    def _z_pit(key: str) -> dict[str, float]:
        raw: dict[str, float] = {}
        for s in pit_eligible:
            val = pit_feats_by_sym[s].get(key)
            if val is not None:
                raw[s] = val
        return _winsorized_zscores(raw)

    z_gp = _z_pit("pit_ttm_gp_ta")
    z_ocf = _z_pit("pit_ttm_ocf_ta")
    z_acc = _z_pit("pit_ttm_accruals_q")
    z_stab = _z_pit("pit_margin_stability")
    z_saf = _z_pit("pit_eq_ta_safety")
    z_gpy = _z_pit("pit_ttm_gp_yoy")
    z_mchg = _z_pit("pit_ttm_margin_chg")

    if cfg.quality_mode == "ttm_qmj":
        q_raw = {
            s: (
                0.40 * (0.50 * z_gp.get(s, 0.0) + 0.50 * z_ocf.get(s, 0.0))
                + 0.30 * (0.50 * z_gpy.get(s, 0.0) + 0.50 * z_mchg.get(s, 0.0))
                + 0.30 * (0.50 * z_stab.get(s, 0.0) + 0.50 * z_saf.get(s, 0.0))
            )
            for s in pit_eligible
        }
    else:
        q_raw = {
            s: (
                0.35 * (0.50 * z_gp.get(s, 0.0) + 0.50 * z_ocf.get(s, 0.0))
                + 0.25 * z_acc.get(s, 0.0)
                + 0.20 * (0.50 * z_gpy.get(s, 0.0) + 0.50 * z_mchg.get(s, 0.0))
                + 0.20 * (0.50 * z_stab.get(s, 0.0) + 0.50 * z_saf.get(s, 0.0))
            )
            for s in pit_eligible
        }
    z_qual = _winsorized_zscores(q_raw)

    # 4. Ranking & Positive-Momentum Trend Gate
    candidates: list[tuple[float, str]] = []
    for sym in pit_eligible:
        if sym not in z_mom:
            continue
        s100 = sma100.get(sym)
        s200 = sma200.get(sym)
        if cfg.trend_gate == "baseline":
            if s100 is None:
                continue
            if s100 <= -0.02 and (s200 is None or s200 <= 0.0):
                continue
            if res_raw[sym] <= 0.0:
                continue
        elif cfg.trend_gate == "sma200_or_mom":
            if res_raw[sym] <= 0.0 and (s200 is None or s200 <= 0.0):
                continue
        elif cfg.trend_gate == "mom_only" and res_raw[sym] <= 0.0:
            continue

        bonus = cfg.retention_bonus if (cfg.hold_rank_limit == 0 and sym in held_stocks) else 0.0
        composite = (
            (1.0 - cfg.quality_weight) * z_mom[sym]
            + cfg.quality_weight * z_qual.get(sym, 0.0)
            + bonus
        )
        candidates.append((composite, sym))

    candidates.sort(key=lambda item: (-item[0], item[1]))

    # 5. Pillar 4A: Selection with Sector Cap & Rank Hysteresis Buffer (enter top-10, hold top-16)
    selected: list[str] = []
    sec_counts: Counter[str] = Counter()
    if cfg.hold_rank_limit > cfg.top_n and held_stocks:
        top_buffer = [sym for _, sym in candidates[: cfg.hold_rank_limit]]
        for sym in top_buffer:
            if sym in held_stocks:
                sec = US_SECTOR_BY_SYMBOL[sym]
                if sec_counts[sec] < cfg.sector_cap:
                    selected.append(sym)
                    sec_counts[sec] += 1
                    if len(selected) >= cfg.top_n:
                        break
        if len(selected) < cfg.top_n:
            sel_set = set(selected)
            for _, sym in candidates:
                if sym in sel_set:
                    continue
                sec = US_SECTOR_BY_SYMBOL[sym]
                if sec_counts[sec] >= cfg.sector_cap:
                    continue
                selected.append(sym)
                sel_set.add(sym)
                sec_counts[sec] += 1
                if len(selected) >= cfg.top_n:
                    break
    else:
        for _, sym in candidates:
            sec = US_SECTOR_BY_SYMBOL[sym]
            if sec_counts[sec] >= cfg.sector_cap:
                continue
            selected.append(sym)
            sec_counts[sec] += 1
            if len(selected) >= cfg.top_n:
                break

    # 6. Pillar 2: Smooth 2-Param Barroso-Santa-Clara MB Downside-Vol x Breadth Overlay
    if cfg.risk_mode == "no_overlay":
        risk_scale = 1.0
    elif cfg.risk_mode == "mb_dvol":
        eff_dv = max(mb_dv20 or 0.10, 0.85 * (mb_dv60 or 0.10))
        risk_scale = min(1.0, max(cfg.min_equity_scale, cfg.target_vol / max(eff_dv, 0.05)))
    else:
        eff_dv = max(mb_dv20 or 0.13, 0.85 * (mb_dv60 or 0.14))
        vol_scale = min(1.0, cfg.target_vol / max(eff_dv, 0.06))
        brd_scale = min(1.0, max(0.25, breadth_100 / max(cfg.breadth_pivot, 0.10)))
        risk_scale = min(1.0, max(cfg.min_equity_scale, vol_scale * brd_scale))

    equity_budget = float(INVESTED_BUDGET) * min(1.0, max(0.0, risk_scale))

    aim_weights: dict[str, float] = {}
    if selected and equity_budget > 0.01:
        if cfg.stock_vol_mode == "equal":
            inv_vols = dict.fromkeys(selected, 1.0)
        elif cfg.stock_vol_mode == "v60":
            inv_vols = {sym: 1.0 / max(v60.get(sym) or 0.20, 0.12) for sym in selected}
        elif cfg.stock_vol_mode == "dv60":
            inv_vols = {sym: 1.0 / max(dv60.get(sym) or 0.14, 0.08) for sym in selected}
        else:
            inv_vols = {sym: 1.0 / max(v20.get(sym) or 0.20, 0.12) for sym in selected}

        if cfg.renormalize_cap:
            aim_weights = _waterfill_capped_weights(inv_vols, equity_budget, cfg.single_name_cap)
        else:
            inv_sum = sum(inv_vols.values())
            for sym in selected:
                aim_weights[sym] = min(
                    cfg.single_name_cap, equity_budget * (inv_vols[sym] / inv_sum)
                )

    eq_used = sum(aim_weights.values())
    shy_weight = max(0.0, float(INVESTED_BUDGET) - eq_used)
    if shy_weight >= 0.005:
        aim_weights["SHY.US"] = shy_weight

    # 7. Pillar 4B: 2.5% No-Trade Drift Lock & Per-Position Pinning
    final_weights = dict(aim_weights)
    pinned_syms: set[str] = set()
    skipped_rebalance = False

    if actual_sleeve_weights is not None and cfg.drift_band > 0.0:
        cur_w = {str(s): float(w) for s, w in actual_sleeve_weights.items() if float(w) > 0.0}
        cur_eq_syms = frozenset(s for s in cur_w if s != "SHY.US" and cur_w[s] > 0.001)
        new_eq_syms = frozenset(s for s in aim_weights if s != "SHY.US")
        cur_eq_tot = sum(cur_w.get(s, 0.0) for s in cur_eq_syms)
        aim_eq_tot = sum(aim_weights.get(s, 0.0) for s in new_eq_syms)

        if cur_eq_syms == new_eq_syms:
            max_drift = max(
                (abs(aim_weights.get(s, 0.0) - cur_w.get(s, 0.0)) for s in new_eq_syms),
                default=0.0,
            )
            if max_drift <= cfg.drift_band and abs(aim_eq_tot - cur_eq_tot) <= cfg.budget_band:
                skipped_rebalance = True
                final_weights = dict(cur_w)
                pinned_syms = set(cur_eq_syms)

        if not skipped_rebalance and cur_w:
            pinned: dict[str, float] = {}
            for s, aw in aim_weights.items():
                if s == "SHY.US":
                    continue
                cw = cur_w.get(s, 0.0)
                if cw > 0.001 and abs(aw - cw) <= cfg.drift_band:
                    pinned[s] = cw
                    pinned_syms.add(s)
                else:
                    pinned[s] = aw
            eq_tot_p = sum(pinned.values())
            if eq_tot_p > float(INVESTED_BUDGET):
                excess = eq_tot_p - float(INVESTED_BUDGET)
                adj_names = [s for s in pinned if s not in pinned_syms]
                adj_sum = sum(pinned[s] for s in adj_names)
                if adj_sum > excess + 1e-6:
                    factor = (adj_sum - excess) / adj_sum
                    for s in adj_names:
                        pinned[s] *= factor
                else:
                    factor = float(INVESTED_BUDGET) / eq_tot_p
                    for s in pinned:
                        pinned[s] *= factor
                    pinned_syms.clear()
                eq_tot_p = sum(pinned.values())
            shy_p = max(0.0, float(INVESTED_BUDGET) - eq_tot_p)
            if shy_p >= 0.005:
                pinned["SHY.US"] = shy_p
            final_weights = pinned

    quantized: dict[str, Decimal] = {}
    for sym in sorted(final_weights):
        w_val = final_weights[sym]
        if sym in pinned_syms:
            w_val = w_val + 1e-7
        qw = _q_weight(w_val)
        if qw > 0:
            quantized[sym] = qw
    total_q = sum(quantized.values(), Decimal(0))
    if total_q > INVESTED_BUDGET and quantized:
        excess_q = total_q - INVESTED_BUDGET
        trim_pool = [k for k in quantized if k not in pinned_syms]
        if "SHY.US" in quantized and quantized["SHY.US"] > excess_q:
            quantized["SHY.US"] = quantized["SHY.US"] - excess_q
        elif trim_pool:
            largest = max(trim_pool, key=lambda k: quantized[k])
            quantized[largest] = max(Decimal(0), quantized[largest] - excess_q)
        else:
            largest = max(quantized, key=lambda k: quantized[k])
            quantized[largest] = max(Decimal(0), quantized[largest] - excess_q)
    quantized = {k: v for k, v in quantized.items() if v > 0}

    final_held = sorted(s for s in quantized if s != "SHY.US")
    non_shy_sum = sum(float(w) for s, w in quantized.items() if s != "SHY.US")
    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "strategy": "winner1_us_sqm_v2_accruals_1w",
        "pit_eligible_count": len(pit_eligible),
        "selected_count": len(final_held),
        "selected": final_held,
        "sectors": dict(sec_counts),
        "breadth_100": round(breadth_100, 4),
        "mb_dvol_20d": round(mb_dv20, 6) if mb_dv20 is not None else None,
        "mb_dvol_60d": round(mb_dv60, 6) if mb_dv60 is not None else None,
        "risk_scale": round(risk_scale, 4),
        "skipped_rebalance": skipped_rebalance,
        "retained_via_drift_band": skipped_rebalance,
        "pinned_symbols": sorted(pinned_syms),
        "shy_weight": float(quantized.get("SHY.US", Decimal(0))),
        "defensive_slack": round(min(1.0, max(0.0, 1.0 - non_shy_sum)), 6),
    }
    return quantized, diagnostics


@dataclass(frozen=True)
class _AlignedEquityUniverse:
    """Equity bars validated as contiguous trailing suffixes of the `SPY.US` session spine."""

    active_equities: list[str]
    bars_by_sym: dict[str, list[UsBarRecord]]
    closes_by_sym: dict[str, list[float]]
    highs_by_sym: dict[str, list[float]]
    rets_by_sym: dict[str, list[float]]
    start_idx_by_sym: dict[str, int]
    suffix_aligned_symbols: list[str]
    missing_on_asof_symbols: list[str]
    excluded_alignment_symbols: list[str]


def _align_equity_bars_to_sessions(
    symbols: Sequence[str],
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    hist_dates: Sequence[date],
) -> _AlignedEquityUniverse:
    """Align universe equities onto `hist_dates` (shared by live & daily-curve replay).

    - Missing bars or bars ending strictly before `hist_dates[-1]` are skipped and recorded in
      `missing_on_asof_symbols` (and `excluded_alignment_symbols`).
    - Bars ending on `hist_dates[-1]` that match a contiguous trailing suffix of `hist_dates`
      (`bar_dates == hist_dates[-len(bar_dates):]`) are accepted cleanly; strictly shorter
      suffixes (such as post-start IPOs) are recorded in `suffix_aligned_symbols` with their
      `start_idx = len(hist_dates) - len(bar_dates)` offset.
    - Any interior gap, duplicate session, extra non-SPY session, or history longer than
      `hist_dates` raises `ValueError` identically across live and replay paths.
    """
    if not hist_dates:
        raise ValueError("SPY.US session spine must be non-empty")
    dates_list = list(hist_dates)
    n_h = len(dates_list)
    end_date = dates_list[-1]
    dates_set = set(dates_list)

    active_equities: list[str] = []
    bars_by_sym: dict[str, list[UsBarRecord]] = {}
    closes_by_sym: dict[str, list[float]] = {}
    highs_by_sym: dict[str, list[float]] = {}
    rets_by_sym: dict[str, list[float]] = {}
    start_idx_by_sym: dict[str, int] = {}
    suffix_aligned: list[str] = []
    missing_on_asof: list[str] = []

    for sym in symbols:
        bars = sorted(
            (b for b in eod_by_symbol.get(sym, ()) if b.session <= end_date),
            key=lambda b: b.session,
        )
        if not bars or bars[-1].session != end_date:
            missing_on_asof.append(sym)
            continue
        bar_dates = [b.session for b in bars]
        n_b = len(bar_dates)
        if n_b > n_h or bar_dates != dates_list[n_h - n_b :]:
            if len(set(bar_dates)) != n_b:
                detail = "duplicate session dates"
            elif n_b > n_h:
                detail = f"{n_b} bars exceed SPY.US history length {n_h}"
            else:
                extra = [d for d in bar_dates if d not in dates_set]
                if extra:
                    detail = f"non-SPY session {extra[0].isoformat()}"
                else:
                    first_idx = dates_list.index(bar_dates[0])
                    missing = sorted(set(dates_list[first_idx:]) - set(bar_dates))
                    detail = (
                        f"missing {len(missing)} interior session(s), first={missing[0].isoformat()}"
                        if missing
                        else "non-contiguous session alignment"
                    )
            raise ValueError(
                f"{sym} history sessions do not align with SPY.US through {end_date} ({detail})"
            )

        start_idx = n_h - n_b
        if start_idx > 0:
            suffix_aligned.append(sym)
        active_equities.append(sym)
        bars_by_sym[sym] = bars
        cs = [b.adj_close for b in bars]
        hs = [b.adj_high if b.adj_high > 0.0 else b.adj_close for b in bars]
        closes_by_sym[sym] = cs
        highs_by_sym[sym] = hs
        rets_by_sym[sym] = [b / a - 1.0 for a, b in itertools.pairwise(cs)]
        start_idx_by_sym[sym] = start_idx

    sorted_missing = sorted(missing_on_asof)
    return _AlignedEquityUniverse(
        active_equities=active_equities,
        bars_by_sym=bars_by_sym,
        closes_by_sym=closes_by_sym,
        highs_by_sym=highs_by_sym,
        rets_by_sym=rets_by_sym,
        start_idx_by_sym=start_idx_by_sym,
        suffix_aligned_symbols=sorted(suffix_aligned),
        missing_on_asof_symbols=sorted_missing,
        excluded_alignment_symbols=list(sorted_missing),
    )


def _summarize_sqm_v2_data_health(
    asof_date: date,
    close_utc: datetime,
    active_equities: Sequence[str],
    pit_eligible_count: int,
    sec_reports_by_sym: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    suffix_aligned_symbols: Sequence[str],
    missing_on_asof_symbols: Sequence[str],
    excluded_alignment_symbols: Sequence[str],
) -> dict[str, list[str]]:
    """Build deterministic read-only fundamental staleness & alignment diagnostics."""
    stale_syms: list[str] = []
    missing_fund_syms: list[str] = []
    mixed_ccy_syms: list[str] = []

    for sym in active_equities:
        vis = [rep for rep in sec_reports_by_sym.get(sym, ()) if rep["available_utc"] < close_utc]
        if not vis:
            missing_fund_syms.append(sym)
            continue
        by_yq: dict[tuple[int, int], Mapping[str, Any]] = {}
        for rep in vis:
            by_yq[(int(rep["fiscal_year"]), int(rep["quarter"]))] = rep
        sorted_yqs = sorted(by_yq.keys())
        cur_rep = by_yq[sorted_yqs[-1]]
        age_days = (asof_date - cur_rep["report_date"]).days
        if age_days > FINANCIAL_TTL_DAYS:
            stale_syms.append(sym)
            continue
        cur_ccy = _report_currency(cur_rep)
        last4 = [by_yq[yq] for yq in sorted_yqs[-4:]]
        if not cur_ccy or (len(last4) == 4 and not all(_report_currency(r) == cur_ccy for r in last4)):
            mixed_ccy_syms.append(sym)

    stale_sorted = sorted(stale_syms)
    missing_fund_sorted = sorted(missing_fund_syms)
    mixed_ccy_sorted = sorted(mixed_ccy_syms)
    suffix_sorted = sorted(suffix_aligned_symbols)
    missing_asof_sorted = sorted(missing_on_asof_symbols)
    excluded_sorted = sorted(excluded_alignment_symbols)

    warnings: list[str] = []
    if stale_sorted:
        warnings.append(
            f"Stale fundamentals (age > {FINANCIAL_TTL_DAYS}d) for {len(stale_sorted)} active "
            f"equity(ies): {', '.join(stale_sorted)}"
        )
    if missing_fund_sorted:
        warnings.append(
            f"Missing visible fundamentals for {len(missing_fund_sorted)} active "
            f"equity(ies): {', '.join(missing_fund_sorted)}"
        )
    if mixed_ccy_sorted:
        warnings.append(
            f"Mixed reportedCurrency in trailing 4Q window for {len(mixed_ccy_sorted)} active "
            f"equity(ies): {', '.join(mixed_ccy_sorted)}"
        )
    if missing_asof_sorted:
        warnings.append(
            f"Missing EOD bar on {asof_date.isoformat()} for {len(missing_asof_sorted)} universe "
            f"equity(ies): {', '.join(missing_asof_sorted)}"
        )
    if len(active_equities) >= 10 and pit_eligible_count < len(active_equities) - 3:
        warnings.append(
            f"Low PIT fundamental eligibility: {pit_eligible_count}/{len(active_equities)} active "
            f"equities passed quality gate (expected >= {len(active_equities) - 3})"
        )

    return {
        "stale_fundamentals_symbols": stale_sorted,
        "missing_fundamentals_symbols": missing_fund_sorted,
        "suffix_aligned_symbols": suffix_sorted,
        "missing_on_asof_symbols": missing_asof_sorted,
        "excluded_alignment_symbols": excluded_sorted,
        "data_health_warnings": warnings,
    }


def compute_us_sqm_v2_targets(
    asof_date: date,
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    fundamentals_rows: Sequence[Mapping[str, Any]],
    *,
    held_stocks: frozenset[str] | None = None,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    config: UsSqmV2Config | None = None,
    top_n: int | None = None,
    hold_rank_limit: int | None = None,
    sector_cap: int | None = None,
    single_name_cap: float | None = None,
    drift_band: float | None = None,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute Track 3 W1 `winner1_us_sqm_v2_accruals_1w` sleeve weights as of `asof_date`."""
    cfg = config or _DEFAULT_SQM_V2_CONFIG
    overrides: dict[str, Any] = {}
    if top_n is not None:
        overrides["top_n"] = top_n
    if hold_rank_limit is not None:
        overrides["hold_rank_limit"] = hold_rank_limit
    if sector_cap is not None:
        overrides["sector_cap"] = sector_cap
    if single_name_cap is not None:
        overrides["single_name_cap"] = single_name_cap
    if drift_band is not None:
        overrides["drift_band"] = drift_band
    if overrides:
        cfg = replace(cfg, **overrides)

    close_utc, _ = us_close_and_cutoff(asof_date)

    spy_bars = sorted(
        (b for b in eod_by_symbol.get("SPY.US", ()) if b.session <= asof_date),
        key=lambda b: b.session,
    )
    shy_bars = sorted(
        (b for b in eod_by_symbol.get("SHY.US", ()) if b.session <= asof_date),
        key=lambda b: b.session,
    )
    if not spy_bars or spy_bars[-1].session != asof_date:
        raise ValueError(f"SPY.US lacks EOD bar on {asof_date}")
    if not shy_bars or shy_bars[-1].session != asof_date:
        raise ValueError(f"SHY.US lacks EOD bar on {asof_date}")

    hist_dates = [b.session for b in spy_bars]
    if [b.session for b in shy_bars] != hist_dates:
        raise ValueError(f"SHY.US history sessions do not align with SPY.US through {asof_date}")

    spy_closes = [b.adj_close for b in spy_bars]
    shy_closes = [b.adj_close for b in shy_bars]
    spy_rets = [b / a - 1.0 for a, b in itertools.pairwise(spy_closes)]
    shy_rets = [b / a - 1.0 for a, b in itertools.pairwise(shy_closes)]

    aligned = _align_equity_bars_to_sessions(US_EQUITY_STOCKS, eod_by_symbol, hist_dates)

    n_r = len(spy_rets)
    mb_slice = _compute_mom_basket_rets_slice(
        aligned.active_equities,
        aligned.closes_by_sym,
        aligned.rets_by_sym,
        max(0, n_r - 60),
        n_r,
        start_idx_by_sym=aligned.start_idx_by_sym,
    )
    mb_dv20 = _compute_downside_ret_vol(mb_slice, 20)
    mb_dv60 = _compute_downside_ret_vol(mb_slice, 60)

    sec_reports_by_sym = _parse_sec_reports_v2(fundamentals_rows)

    if held_stocks is not None:
        eff_held = held_stocks
    elif actual_sleeve_weights is not None:
        eff_held = frozenset(
            str(s) for s, w in actual_sleeve_weights.items() if str(s) != "SHY.US" and float(w) > 0.001
        )
    else:
        eff_held = frozenset()

    targets, diag = _evaluate_sqm_v2_step(
        asof_date,
        aligned.active_equities,
        aligned.closes_by_sym,
        aligned.highs_by_sym,
        aligned.rets_by_sym,
        spy_rets,
        shy_rets,
        mb_dv20,
        mb_dv60,
        sec_reports_by_sym,
        close_utc,
        held_stocks=eff_held,
        actual_sleeve_weights=actual_sleeve_weights,
        cfg=cfg,
    )
    diag.update(
        _summarize_sqm_v2_data_health(
            asof_date,
            close_utc,
            aligned.active_equities,
            int(diag["pit_eligible_count"]),
            sec_reports_by_sym,
            suffix_aligned_symbols=aligned.suffix_aligned_symbols,
            missing_on_asof_symbols=aligned.missing_on_asof_symbols,
            excluded_alignment_symbols=aligned.excluded_alignment_symbols,
        )
    )
    return targets, diag


def compute_us_sqm_v2_daily_curve(
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    fundamentals_rows: Sequence[Mapping[str, Any]],
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    config: UsSqmV2Config | None = None,
    oneway_cost_bps: float = 1.0,
) -> dict[str, Any]:
    """Reconstruct causal daily NAV and defensive slack for `winner1_us_sqm_v2_accruals_1w`."""
    cfg = config or _DEFAULT_SQM_V2_CONFIG
    spy_all = sorted(eod_by_symbol.get("SPY.US", ()), key=lambda b: b.session)
    shy_all = sorted(eod_by_symbol.get("SHY.US", ()), key=lambda b: b.session)
    if not spy_all or not shy_all:
        raise ValueError("SPY.US and SHY.US bars are required for us_sqm_v2 daily curve")

    eff_end = end_date if end_date is not None else spy_all[-1].session
    spy_cut = [b for b in spy_all if b.session <= eff_end]
    shy_cut = [b for b in shy_all if b.session <= eff_end]
    if not spy_cut:
        raise ValueError(f"No SPY.US sessions on or before {eff_end}")
    all_dates = [b.session for b in spy_cut]
    if [b.session for b in shy_cut] != all_dates:
        raise ValueError("SHY.US sessions do not align with SPY.US")

    if start_date is not None:
        eff_start = start_date
    else:
        default_2024 = next((d for d in all_dates if d >= date(2024, 1, 2)), None)
        eff_start = default_2024 if default_2024 is not None else all_dates[0]

    bt_indices = [i for i, d in enumerate(all_dates) if eff_start <= d <= eff_end]
    if not bt_indices:
        raise ValueError(f"No SPY.US sessions in [{eff_start}, {eff_end}]")

    bt_sessions = [all_dates[i] for i in bt_indices]
    week_ends = week_end_sessions(bt_sessions, next_market_session("US", bt_sessions[-1]))

    spy_closes = [b.adj_close for b in spy_cut]
    shy_closes = [b.adj_close for b in shy_cut]
    spy_rets_all = [b / a - 1.0 for a, b in itertools.pairwise(spy_closes)]
    shy_rets_all = [b / a - 1.0 for a, b in itertools.pairwise(shy_closes)]

    aligned = _align_equity_bars_to_sessions(US_EQUITY_STOCKS, eod_by_symbol, all_dates)
    active_equities = aligned.active_equities
    bars_by_sym: dict[str, list[UsBarRecord]] = {
        "SPY.US": spy_cut,
        "SHY.US": shy_cut,
        **aligned.bars_by_sym,
    }
    closes_all: dict[str, list[float]] = {
        "SPY.US": spy_closes,
        "SHY.US": shy_closes,
        **aligned.closes_by_sym,
    }
    highs_all = aligned.highs_by_sym
    rets_all = aligned.rets_by_sym
    start_idx_by_sym = aligned.start_idx_by_sym

    mb_rets_all = _compute_mom_basket_rets_aligned(
        active_equities,
        closes_all,
        rets_all,
        0,
        len(spy_rets_all),
        start_idx_by_sym=start_idx_by_sym,
    )
    sec_reports_by_sym = _parse_sec_reports_v2(fundamentals_rows)

    cost_rate = oneway_cost_bps / 10_000.0
    cash = 1.0
    shares: dict[str, float] = {}
    pending_targets: dict[str, Decimal] | None = None
    held_stocks: frozenset[str] = frozenset()
    initialized = False
    final_weights: dict[str, Decimal] = {}

    out_sessions: list[str] = []
    out_navs: list[float] = []
    out_rets: list[float] = []
    out_slack: dict[str, float] = {}
    prev_nav = 1.0

    for idx in bt_indices:
        sess = all_dates[idx]

        # 1. Execute prior-close targets at today's open (strictly causal T+1 open fill)
        if pending_targets is not None:
            open_px: dict[str, float] = {}
            for sym in set(shares) | set(pending_targets):
                s_bars_opt = bars_by_sym.get(sym)
                if s_bars_opt is not None:
                    local_idx = idx - start_idx_by_sym.get(sym, 0)
                    if 0 <= local_idx < len(s_bars_opt):
                        bar = s_bars_opt[local_idx]
                        open_px[sym] = (
                            bar.adj_close * (bar.raw_open / bar.raw_close)
                            if bar.raw_close > 0.0
                            else bar.adj_close
                        )
            open_eq = cash + sum(shares[s] * open_px[s] for s in shares if s in open_px)
            if open_eq > 0.0:
                new_shares: dict[str, float] = {}
                turnover = 0.0
                for sym in sorted(set(shares) | set(pending_targets)):
                    px = open_px.get(sym)
                    if px is None or px <= 0.0:
                        if sym in shares:
                            new_shares[sym] = shares[sym]
                        continue
                    old_val = shares.get(sym, 0.0) * px
                    tgt_w = float(pending_targets.get(sym, Decimal(0)))
                    new_val = tgt_w * open_eq
                    turnover += abs(new_val - old_val)
                    if new_val > 0.0:
                        new_shares[sym] = new_val / px
                invested_val = sum(new_shares[s] * open_px[s] for s in new_shares if s in open_px)
                cash = open_eq - invested_val - turnover * cost_rate
                shares = new_shares
            pending_targets = None

        # 2. Mark to market at session close
        nav = cash + sum(
            shares[s] * closes_all[s][idx - start_idx_by_sym.get(s, 0)]
            for s in shares
            if s in closes_all and 0 <= idx - start_idx_by_sym.get(s, 0) < len(closes_all[s])
        )
        shy_mv = shares.get("SHY.US", 0.0) * closes_all["SHY.US"][idx]
        slack = min(1.0, max(0.0, (cash + shy_mv) / nav)) if nav > 0.0 else 1.0

        iso = sess.isoformat()
        out_sessions.append(iso)
        out_navs.append(nav)
        out_rets.append(nav / prev_nav - 1.0 if prev_nav > 0.0 else 0.0)
        out_slack[iso] = slack
        prev_nav = nav

        # 3. Weekly rebalance at close
        if (not initialized) or (sess in week_ends):
            close_utc, _ = us_close_and_cutoff(sess)
            n_r = idx
            mb_slice = [r for r in mb_rets_all[max(0, n_r - 60) : n_r] if r is not None]
            mb_dv20 = _compute_downside_ret_vol(mb_slice, 20)
            mb_dv60 = _compute_downside_ret_vol(mb_slice, 60)

            actual_w: dict[str, float] | None = None
            if initialized and nav > 0.0:
                actual_w = {
                    s: (shares[s] * closes_all[s][idx - start_idx_by_sym.get(s, 0)]) / nav
                    for s in shares
                    if shares[s] > 0.0
                    and s in closes_all
                    and 0 <= idx - start_idx_by_sym.get(s, 0) < len(closes_all[s])
                }

            step_active = [s for s in active_equities if start_idx_by_sym[s] <= idx]
            step_closes = {s: closes_all[s][: idx - start_idx_by_sym[s] + 1] for s in step_active}
            step_highs = {s: highs_all[s][: idx - start_idx_by_sym[s] + 1] for s in step_active}
            step_rets = {s: rets_all[s][: idx - start_idx_by_sym[s]] for s in step_active}

            targets, diag = _evaluate_sqm_v2_step(
                sess,
                step_active,
                step_closes,
                step_highs,
                step_rets,
                spy_rets_all[:n_r],
                shy_rets_all[:n_r],
                mb_dv20,
                mb_dv60,
                sec_reports_by_sym,
                close_utc,
                held_stocks=held_stocks,
                actual_sleeve_weights=actual_w,
                cfg=cfg,
            )
            initialized = True
            if not diag["skipped_rebalance"]:
                held_stocks = frozenset(s for s in targets if s != "SHY.US")
                pending_targets = targets
                final_weights = targets

    return {
        "sessions": out_sessions,
        "navs": out_navs,
        "daily_returns": out_rets,
        "defensive_slack": out_slack,
        "final_weights": final_weights,
        "final_held_stocks": sorted(held_stocks),
        "suffix_aligned_symbols": aligned.suffix_aligned_symbols,
        "missing_on_asof_symbols": aligned.missing_on_asof_symbols,
        "excluded_alignment_symbols": aligned.excluded_alignment_symbols,
    }
