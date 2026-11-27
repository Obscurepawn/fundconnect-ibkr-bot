"""Standalone implementation of Strategy 3: `hk_etf_southbound_rot_v1`."""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from ..config import (
    HK_BENCHMARK_ETF,
    HK_EQUITY_ETFS,
    HK_ETF_UNIVERSE,
    HK_GOLD_ETF,
    HK_MONEY_ETF,
    HK_TZ,
)
from ..data.calendars import hk_close_time
from ..data.indexone import HkBarRecord

_QUANT = Decimal("0.00000001")


def quantize_hk_weights(raw_weights: Mapping[str, float], max_gross: Decimal) -> dict[str, Decimal]:
    """Convert nonnegative float weights into exact Fixed8 Decimals summing to `<= max_gross`."""
    positive = {k: v for k, v in sorted(raw_weights.items()) if math.isfinite(v) and v > 1e-6}
    if not positive:
        return {}
    total = sum(positive.values())
    cap_float = float(max_gross)
    scale = min(1.0, cap_float / total) if total > cap_float else 1.0
    result: dict[str, Decimal] = {}
    running = Decimal(0)
    for sym, w in positive.items():
        dec = Decimal(str(w * scale)).quantize(_QUANT)
        if running + dec > max_gross:
            dec = max(Decimal(0), (max_gross - running).quantize(_QUANT))
        if dec > 0:
            result[sym] = dec
            running += dec
    return result


def _parse_ymd(ymd: str) -> date:
    return date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]))


def _rolling_zscore(series: Sequence[float], window: int = 60) -> list[float | None]:
    out: list[float | None] = []
    for idx in range(len(series)):
        if idx + 1 < window:
            out.append(None)
            continue
        seg = series[idx + 1 - window : idx + 1]
        sd = statistics.stdev(seg)
        if sd <= 1e-12:
            out.append(0.0)
        else:
            z = (seg[-1] - statistics.fmean(seg)) / sd
            out.append(max(-3.5, min(3.5, z)))
    return out


def compute_southbound_macro_at_session(
    asof_date: date,
    all_sessions: Sequence[date],
    next_session: date,
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
) -> tuple[float | None, float | None]:
    """Compute `(sb_trend_z, sb_composite_z60)` stamped strictly T+1 08:30 HKT (`<= asof close`)."""
    extended_sessions = (*all_sessions, next_session)
    by_date: dict[str, dict[str, int]] = defaultdict(dict)
    for row in hk_hold_rows:
        by_date[str(row["trade_date"])][str(row["ts_code"])] = int(row["vol"])

    ggt_by_date: dict[str, tuple[float, float]] = {}
    for row in ggt_rows:
        ggt_by_date[str(row["trade_date"])] = (
            float(row["buy_amount"]),
            float(row["sell_amount"]),
        )

    hold_dates = sorted(by_date)
    breadth_dates: list[date] = []
    breadth_vals: list[float] = []
    breadth20_vals: list[float] = []
    net_flow_vals: list[float] = []
    net_flow20_vals: list[float] = []
    ggt_sorted = sorted(ggt_by_date)

    for idx, td_str in enumerate(hold_dates):
        if idx < 20:
            continue
        cur = by_date[td_str]
        prev5 = by_date[hold_dates[idx - 5]]
        prev20 = by_date[hold_dates[idx - 20]]
        common5 = [tc for tc in cur if tc in prev5 and prev5[tc] > 0]
        common20 = [tc for tc in cur if tc in prev20 and prev20[tc] > 0]
        if len(common5) < 200 or len(common20) < 200:
            continue
        adv5 = sum(1 for tc in common5 if cur[tc] > prev5[tc]) / len(common5)
        adv20 = sum(1 for tc in common20 if cur[tc] > prev20[tc]) / len(common20)

        g_idx = bisect_right(ggt_sorted, td_str)
        if g_idx >= 5:
            g_slice5 = [ggt_by_date[ggt_sorted[j]] for j in range(g_idx - 5, g_idx)]
            b5 = sum(x[0] for x in g_slice5)
            s5 = sum(x[1] for x in g_slice5)
            net_ratio5 = (b5 - s5) / max(b5 + s5, 1e-6)
        else:
            net_ratio5 = 0.0
        if g_idx >= 20:
            g_slice20 = [ggt_by_date[ggt_sorted[j]] for j in range(g_idx - 20, g_idx)]
            b20 = sum(x[0] for x in g_slice20)
            s20 = sum(x[1] for x in g_slice20)
            net_ratio20 = (b20 - s20) / max(b20 + s20, 1e-6)
        else:
            net_ratio20 = net_ratio5

        breadth_dates.append(_parse_ymd(td_str))
        breadth_vals.append(adv5)
        breadth20_vals.append(adv20)
        net_flow_vals.append(net_ratio5)
        net_flow20_vals.append(net_ratio20)

    b_z60 = _rolling_zscore(breadth_vals, 60)
    f_z60 = _rolling_zscore(net_flow_vals, 60)
    b20_z100 = _rolling_zscore(breadth20_vals, 100)
    f20_z100 = _rolling_zscore(net_flow20_vals, 100)

    cutoff_hkt = hk_close_time(asof_date)
    by_avail: dict[datetime, tuple[float, float]] = {}
    for obs_d, bz, fz, b20z, f20z in zip(
        breadth_dates, b_z60, f_z60, b20_z100, f20_z100, strict=True
    ):
        if bz is None or fz is None or b20z is None or f20z is None:
            continue
        pos = bisect_right(extended_sessions, obs_d)
        if pos >= len(extended_sessions):
            continue
        avail_session = extended_sessions[pos]
        avail_dt = datetime.combine(avail_session, time(8, 30), tzinfo=HK_TZ)
        if avail_dt <= cutoff_hkt:
            comp_z = 0.60 * bz + 0.40 * fz
            trend_z = 0.60 * b20z + 0.40 * f20z
            by_avail[avail_dt] = (trend_z, comp_z)

    if not by_avail:
        return None, None
    return by_avail[max(by_avail)]


def compute_hk_etf_targets(
    asof_date: date,
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
    *,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    max_gross: Decimal = Decimal("0.94000000"),
    target_count: int = 2,
    hold_buffer_rank: int = 3,
    drift_threshold: float = 0.075,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute `hk_etf_southbound_rot_v1` sleeve weights as of `asof_date` close."""
    sess_up_to = [d for d in all_sessions if d <= asof_date]
    if not sess_up_to or sess_up_to[-1] != asof_date or len(sess_up_to) < 121:
        raise ValueError(f"Insufficient HKEX session history up to {asof_date}")

    sb_trend_z, sb_z60 = compute_southbound_macro_at_session(
        asof_date, sess_up_to, next_session, hk_hold_rows, ggt_rows
    )
    if sb_trend_z is None or not math.isfinite(sb_trend_z):
        raise ValueError(f"Missing Southbound macro trend Z-score on {asof_date}")

    r5: dict[str, float] = {}
    r20: dict[str, float] = {}
    r60: dict[str, float] = {}
    r120: dict[str, float] = {}
    sma60: dict[str, float] = {}
    vol10: dict[str, float] = {}
    vol20: dict[str, float] = {}
    vol60: dict[str, float] = {}

    for sym in HK_ETF_UNIVERSE:
        closes = [float(bars_by_sym[sym][d].adj_close) for d in sess_up_to]
        rets = [0.0] + [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
        r5[sym] = closes[-1] / closes[-6] - 1.0
        r20[sym] = closes[-1] / closes[-21] - 1.0
        r60[sym] = closes[-1] / closes[-61] - 1.0
        r120[sym] = closes[-1] / closes[-121] - 1.0
        sma60[sym] = closes[-1] / statistics.fmean(closes[-60:]) - 1.0
        vol10[sym] = statistics.stdev(rets[-10:]) * math.sqrt(252.0)
        vol20[sym] = statistics.stdev(rets[-20:]) * math.sqrt(252.0)
        vol60[sym] = statistics.stdev(rets[-60:]) * math.sqrt(252.0)

    hsi_v10 = vol10[HK_BENCHMARK_ETF]
    hsi_v20 = vol20[HK_BENCHMARK_ETF]
    hsi_v60 = vol60[HK_BENCHMARK_ETF]
    hsi_r5 = r5[HK_BENCHMARK_ETF]
    hsi_sma60 = sma60[HK_BENCHMARK_ETF]

    vol_spike_ratio = hsi_v10 / max(hsi_v60, 0.10)
    acute_shock = vol_spike_ratio > 1.50 and hsi_r5 < -0.045
    sb_bear_gate = hsi_sma60 < -0.025 and sb_trend_z < -0.35

    directional_syms = (*HK_EQUITY_ETFS, HK_GOLD_ETF)
    scores: dict[str, float] = {}
    moms: dict[str, float] = {}
    smas: dict[str, float] = {}
    vols: dict[str, float] = {}

    for sym in directional_syms:
        if sym in HK_EQUITY_ETFS and (acute_shock or sb_bear_gate):
            continue
        m20, m60, m120 = r20[sym], r60[sym], r120[sym]
        s60, v20_val = sma60[sym], vol20[sym]
        mom_blend = 0.35 * m20 + 0.40 * m60 + 0.25 * m120
        eff_vol = max(v20_val, 0.11)
        base_score = mom_blend / eff_vol
        if sym in HK_EQUITY_ETFS:
            base_score += 0.25 * sb_trend_z
        scores[sym] = base_score
        moms[sym] = mom_blend
        smas[sym] = s60
        vols[sym] = eff_vol

    ranked = sorted(scores, key=lambda s: (-scores[s], s))
    rank_of = {sym: idx + 1 for idx, sym in enumerate(ranked)}

    actual = dict(actual_sleeve_weights or {})
    held_now = {s for s in directional_syms if actual.get(s, 0.0) > 0.05}

    selected: list[str] = []
    for sym in sorted(held_now, key=lambda s: (rank_of.get(s, 999), s)):
        if (
            sym in rank_of
            and rank_of[sym] <= hold_buffer_rank
            and moms[sym] > -0.01
            and smas[sym] > -0.02
            and len(selected) < target_count
        ):
            selected.append(sym)

    for sym in ranked:
        if len(selected) >= target_count:
            break
        if sym in selected:
            continue
        if moms[sym] > 0.0 and smas[sym] > -0.01 and scores[sym] > 0.05:
            selected.append(sym)

    cap_f = float(max_gross)
    raw_weights: dict[str, float] = {}
    if len(selected) >= 2:
        eq_vol_scale = (
            min(1.0, 0.26 / max(hsi_v20, 0.12))
            if any(s in HK_EQUITY_ETFS for s in selected)
            else 1.0
        )
        dir_budget = cap_f * eq_vol_scale
        inv_vols = {s: 1.0 / vols[s] for s in selected}
        inv_sum = sum(inv_vols.values())
        for s in selected:
            raw_weights[s] = min(0.58, dir_budget * (inv_vols[s] / inv_sum))
        rem = max(0.0, cap_f - sum(raw_weights.values()))
        if rem >= 0.12:
            raw_weights[HK_MONEY_ETF] = rem - 0.02
    elif len(selected) == 1:
        only_sym = selected[0]
        single_w = min(0.62, cap_f * min(1.0, 0.22 / vols[only_sym]))
        raw_weights[only_sym] = single_w
        rem = max(0.0, cap_f - single_w)
        if rem >= 0.10:
            raw_weights[HK_MONEY_ETF] = rem - 0.02
    else:
        raw_weights[HK_MONEY_ETF] = cap_f - 0.02

    proposed = quantize_hk_weights(raw_weights, max_gross)
    retained_drift = False
    if actual:
        all_keys = set(proposed) | set(actual)
        max_diff = max(
            (abs(float(proposed.get(k, Decimal(0))) - actual.get(k, 0.0)) for k in all_keys),
            default=0.0,
        )
        if set(proposed) == set(actual) and max_diff < drift_threshold:
            retained_drift = True
            proposed = quantize_hk_weights(actual, max_gross)

    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "sb_trend_z": round(sb_trend_z, 4),
        "sb_z60": round(sb_z60 or 0.0, 4),
        "acute_shock": acute_shock,
        "selected": selected,
        "retained_via_drift_band": retained_drift,
    }
    return proposed, diagnostics


# ---------------------------------------------------------------------------
# Track 4 W1 (`hk_etf_mm_gp_v2_1w`): Orthogonal 3-Cluster Moreira-Muir + GP
# ---------------------------------------------------------------------------

HK_CORE_CLUSTER: frozenset[str] = frozenset({"2800.HK", "2828.HK", "3033.HK"})


def build_southbound_macro_series(
    all_sessions: Sequence[date],
    next_session: date,
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
) -> tuple[list[tuple[datetime, float, float]], list[tuple[datetime, float]]]:
    """Precompute strictly PIT T+1 08:30 HKT Southbound macro series across `all_sessions`.

    Returns `(primary_series, fallback_z60_series)` where:
    - `primary_series`: sorted `(avail_dt, sb_trend_z, sb_composite_z60)` entries (100d/60d windows).
    - `fallback_z60_series`: sorted `(avail_dt, sb_trend_z60)` entries (60d window warmup fallback).
    """
    extended_sessions = (*all_sessions, next_session)
    by_date: dict[str, dict[str, int]] = defaultdict(dict)
    for row in hk_hold_rows:
        by_date[str(row["trade_date"])][str(row["ts_code"])] = int(row["vol"])

    ggt_by_date: dict[str, tuple[float, float]] = {}
    for row in ggt_rows:
        ggt_by_date[str(row["trade_date"])] = (
            float(row["buy_amount"]),
            float(row["sell_amount"]),
        )

    hold_dates = sorted(by_date)
    ggt_sorted = sorted(ggt_by_date)

    # Primary series (requires common5 >= 200 and common20 >= 200; matches v1 exact semantics)
    prim_dates: list[date] = []
    prim_b5: list[float] = []
    prim_b20: list[float] = []
    prim_f5: list[float] = []
    prim_f20: list[float] = []

    # Fallback 60d series (requires common20 >= 200; matches enriched v2 snapshot)
    fb_dates: list[date] = []
    fb_b20: list[float] = []
    fb_f20: list[float] = []

    for idx, td_str in enumerate(hold_dates):
        if idx < 20:
            continue
        cur = by_date[td_str]
        prev5 = by_date[hold_dates[idx - 5]]
        prev20 = by_date[hold_dates[idx - 20]]
        common20 = [tc for tc in cur if tc in prev20 and prev20[tc] > 0]
        if len(common20) < 200:
            continue
        adv20 = sum(1 for tc in common20 if cur[tc] > prev20[tc]) / len(common20)

        g_idx = bisect_right(ggt_sorted, td_str)
        if g_idx >= 5:
            g_slice5 = [ggt_by_date[ggt_sorted[j]] for j in range(g_idx - 5, g_idx)]
            b5 = sum(x[0] for x in g_slice5)
            s5 = sum(x[1] for x in g_slice5)
            net_ratio5 = (b5 - s5) / max(b5 + s5, 1e-6)
        else:
            net_ratio5 = 0.0
        if g_idx >= 20:
            g_slice20 = [ggt_by_date[ggt_sorted[j]] for j in range(g_idx - 20, g_idx)]
            b20 = sum(x[0] for x in g_slice20)
            s20 = sum(x[1] for x in g_slice20)
            net_ratio20 = (b20 - s20) / max(b20 + s20, 1e-6)
        else:
            net_ratio20 = net_ratio5

        obs_d = _parse_ymd(td_str)
        fb_dates.append(obs_d)
        fb_b20.append(adv20)
        fb_f20.append(net_ratio20)

        common5 = [tc for tc in cur if tc in prev5 and prev5[tc] > 0]
        if len(common5) >= 200:
            adv5 = sum(1 for tc in common5 if cur[tc] > prev5[tc]) / len(common5)
            prim_dates.append(obs_d)
            prim_b5.append(adv5)
            prim_b20.append(adv20)
            prim_f5.append(net_ratio5)
            prim_f20.append(net_ratio20)

    b_z60 = _rolling_zscore(prim_b5, 60)
    f_z60 = _rolling_zscore(prim_f5, 60)
    b20_z100 = _rolling_zscore(prim_b20, 100)
    f20_z100 = _rolling_zscore(prim_f20, 100)

    prim_by_avail: dict[datetime, tuple[float, float]] = {}
    for obs_d, bz, fz, b20z, f20z in zip(
        prim_dates, b_z60, f_z60, b20_z100, f20_z100, strict=True
    ):
        if bz is None or fz is None or b20z is None or f20z is None:
            continue
        pos = bisect_right(extended_sessions, obs_d)
        if pos >= len(extended_sessions):
            continue
        avail_dt = datetime.combine(extended_sessions[pos], time(8, 30), tzinfo=HK_TZ)
        prim_by_avail[avail_dt] = (0.60 * b20z + 0.40 * f20z, 0.60 * bz + 0.40 * fz)

    fb_b20_z60 = _rolling_zscore(fb_b20, 60)
    fb_f20_z60 = _rolling_zscore(fb_f20, 60)
    fb_by_avail: dict[datetime, float] = {}
    for obs_d, bz60, fz60 in zip(fb_dates, fb_b20_z60, fb_f20_z60, strict=True):
        pos = bisect_right(extended_sessions, obs_d)
        if pos >= len(extended_sessions):
            continue
        avail_dt = datetime.combine(extended_sessions[pos], time(8, 30), tzinfo=HK_TZ)
        tz60 = 0.60 * bz60 + 0.40 * fz60 if (bz60 is not None and fz60 is not None) else 0.0
        fb_by_avail[avail_dt] = tz60

    primary_sorted = [(dt, vals[0], vals[1]) for dt, vals in sorted(prim_by_avail.items())]
    fallback_sorted = sorted(fb_by_avail.items())
    return primary_sorted, fallback_sorted


def lookup_southbound_macro_at_cutoff(
    cutoff_hkt: datetime,
    primary_series: Sequence[tuple[datetime, float, float]],
    fallback_z60_series: Sequence[tuple[datetime, float]],
) -> tuple[float | None, float | None]:
    """Lookup latest `(sb_trend_z, sb_composite_z60)` strictly available `<= cutoff_hkt`."""
    if primary_series:
        prim_dts = [item[0] for item in primary_series]
        pos = bisect_right(prim_dts, cutoff_hkt) - 1
        if pos >= 0:
            _, tz, cz = primary_series[pos]
            if math.isfinite(tz):
                return tz, cz
    if fallback_z60_series:
        fb_dts = [item[0] for item in fallback_z60_series]
        pos = bisect_right(fb_dts, cutoff_hkt) - 1
        if pos >= 0:
            _, tz60 = fallback_z60_series[pos]
            if math.isfinite(tz60):
                return tz60, None
    return None, None


def _compute_hk_etf_v2_from_features(
    asof_date: date,
    sb_trend_z: float,
    sb_z60: float | None,
    r5: Mapping[str, float],
    r20: Mapping[str, float],
    r60: Mapping[str, float],
    r120: Mapping[str, float],
    sma20: Mapping[str, float],
    sma60: Mapping[str, float],
    vol10: Mapping[str, float],
    vol20: Mapping[str, float],
    vol60: Mapping[str, float],
    *,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    prev_held_directional: frozenset[str] | set[str] | Sequence[str] | None = None,
    is_cold_start: bool | None = None,
    max_gross: Decimal = Decimal("0.94000000"),
    target_count: int = 3,
    hold_buffer_rank: int = 4,
    drift_threshold: float = 0.065,
    vol_target_eq: float = 0.24,
    vol_target_gold: float = 0.20,
    vol_power: float = 2.0,
    max_single_w: float = 0.56,
    single_asset_cap: float = 0.62,
    partial_lam: float = 0.55,
    shock_vol_ratio: float = 1.50,
    shock_r5: float = -0.040,
    entry_sma20_floor: float = -0.015,
    cluster_dedup: bool = True,
    cond_sb_boost: bool = True,
    use_per_asset_vscale: bool = True,
    fast_shock_exit: bool = True,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Core `hk_etf_mm_gp_v2_1w` decision engine from strictly causal EOD + PIT CCASS features."""
    hsi_v10 = vol10[HK_BENCHMARK_ETF]
    hsi_v20 = vol20[HK_BENCHMARK_ETF]
    hsi_v60 = vol60[HK_BENCHMARK_ETF]
    hsi_r5 = r5[HK_BENCHMARK_ETF]
    hsi_sma60 = sma60[HK_BENCHMARK_ETF]

    acute_shock = (hsi_v10 / max(hsi_v60, 0.10)) > shock_vol_ratio and hsi_r5 < shock_r5
    sb_bear_gate = hsi_sma60 < -0.025 and sb_trend_z < -0.35

    directional_syms = (*HK_EQUITY_ETFS, HK_GOLD_ETF)
    scores: dict[str, float] = {}
    moms: dict[str, float] = {}
    smas: dict[str, float] = {}
    s20s: dict[str, float] = {}
    eff_vols: dict[str, float] = {}
    shocked_syms: set[str] = set()

    for sym in directional_syms:
        if sym in HK_EQUITY_ETFS and (acute_shock or sb_bear_gate):
            if acute_shock:
                shocked_syms.add(sym)
            continue
        m5 = r5.get(sym)
        m20 = r20.get(sym)
        m60 = r60.get(sym)
        m120 = r120.get(sym)
        s20 = sma20.get(sym)
        s60 = sma60.get(sym)
        v10 = vol10.get(sym)
        v20 = vol20.get(sym)
        v60 = vol60.get(sym)
        if any(
            x is None or not math.isfinite(x)
            for x in (m5, m20, m60, m120, s20, s60, v10, v20, v60)
        ):
            continue
        assert (
            m5 is not None
            and m20 is not None
            and m60 is not None
            and m120 is not None
            and s20 is not None
            and s60 is not None
            and v10 is not None
            and v20 is not None
            and v60 is not None
        )

        own_shock = (v10 / max(v60, 0.10)) > shock_vol_ratio and m5 < shock_r5
        if own_shock:
            shocked_syms.add(sym)
            continue

        mom_blend = 0.35 * m20 + 0.40 * m60 + 0.25 * m120
        ev = max(v10, v20, 0.11)
        base_score = mom_blend / max(v20, 0.11)
        if sym in HK_EQUITY_ETFS:
            if cond_sb_boost:
                if s20 > 0.0 and m20 > 0.0:
                    base_score += 0.25 * sb_trend_z
                else:
                    base_score += 0.25 * min(0.0, sb_trend_z)
            else:
                base_score += 0.25 * sb_trend_z

        scores[sym] = base_score
        moms[sym] = mom_blend
        smas[sym] = s60
        s20s[sym] = s20
        eff_vols[sym] = ev

    ranked = sorted(scores, key=lambda s: (-scores[s], s))
    rank_of = {sym: idx + 1 for idx, sym in enumerate(ranked)}

    actual = {
        k: float(v)
        for k, v in (actual_sleeve_weights or {}).items()
        if math.isfinite(float(v)) and float(v) > 0.0
    }
    cold_start = (
        is_cold_start
        if is_cold_start is not None
        else (not actual and not prev_held_directional)
    )
    held_from_actual = {s for s in directional_syms if actual.get(s, 0.0) > 0.05}
    held_fallback = (
        {s for s in prev_held_directional if s in directional_syms}
        if prev_held_directional
        else set()
    )
    held_now = held_from_actual or held_fallback

    def _cluster_blocked(sym: str, cur_sel: list[str]) -> bool:
        if not cluster_dedup:
            return False
        return sym in HK_CORE_CLUSTER and any(x in HK_CORE_CLUSTER for x in cur_sel)

    selected: list[str] = []
    for sym in sorted(held_now, key=lambda s: (rank_of.get(s, 999), s)):
        if (
            sym in rank_of
            and rank_of[sym] <= hold_buffer_rank
            and moms[sym] > -0.01
            and smas[sym] > -0.02
            and len(selected) < target_count
            and not _cluster_blocked(sym, selected)
        ):
            selected.append(sym)

    for sym in ranked:
        if len(selected) >= target_count:
            break
        if sym in selected or _cluster_blocked(sym, selected):
            continue
        if (
            moms[sym] > 0.0
            and smas[sym] > -0.01
            and s20s[sym] > entry_sma20_floor
            and scores[sym] > 0.05
        ):
            selected.append(sym)

    cap_f = float(max_gross)
    aim_w: dict[str, float] = {}

    def _vscale(sym: str) -> float:
        vt = vol_target_gold if sym == HK_GOLD_ETF else vol_target_eq
        ratio = vt / max(eff_vols[sym], 0.12)
        return float(min(1.0, ratio**vol_power))

    if len(selected) >= 2:
        if use_per_asset_vscale:
            inv_vs = {s: 1.0 / (eff_vols[s] ** vol_power) for s in selected}
            inv_sum = sum(inv_vs.values())
            for s in selected:
                aim_w[s] = min(max_single_w, cap_f * (inv_vs[s] / inv_sum) * _vscale(s))
        else:
            eq_scale = (
                min(1.0, (vol_target_eq / max(hsi_v10, hsi_v20, 0.12)) ** vol_power)
                if any(s in HK_EQUITY_ETFS for s in selected)
                else 1.0
            )
            inv_vs = {s: 1.0 / eff_vols[s] for s in selected}
            inv_sum = sum(inv_vs.values())
            for s in selected:
                aim_w[s] = min(max_single_w, cap_f * eq_scale * (inv_vs[s] / inv_sum))
        rem = max(0.0, cap_f - sum(aim_w.values()))
        if rem >= 0.08:
            aim_w[HK_MONEY_ETF] = rem - 0.02
    elif len(selected) == 1:
        s0 = selected[0]
        sw = min(single_asset_cap, cap_f * _vscale(s0))
        aim_w[s0] = sw
        rem = max(0.0, cap_f - sw)
        if rem >= 0.08:
            aim_w[HK_MONEY_ETF] = rem - 0.02
    else:
        aim_w[HK_MONEY_ETF] = cap_f - 0.02

    if partial_lam < 0.999 and not cold_start:
        blended: dict[str, float] = {}
        for k in (*HK_EQUITY_ETFS, HK_GOLD_ETF):
            w_cur = actual.get(k, 0.0)
            w_aim = aim_w.get(k, 0.0)
            w = 0.0 if (fast_shock_exit and k in shocked_syms) else (
                (1.0 - partial_lam) * w_cur + partial_lam * w_aim
            )
            if w >= 0.04:
                blended[k] = w
        d_sum = sum(blended.values())
        if d_sum > cap_f - 0.02:
            fac = (cap_f - 0.02) / d_sum
            blended = {k: v * fac for k, v in blended.items()}
            d_sum = cap_f - 0.02
        rem_mmf = (cap_f - 0.02) - d_sum
        if rem_mmf >= 0.06:
            blended[HK_MONEY_ETF] = rem_mmf
        raw_weights = blended
    else:
        raw_weights = aim_w

    proposed = quantize_hk_weights(raw_weights, max_gross)
    retained_drift = False
    if not cold_start:
        all_keys = set(proposed) | set(actual)
        max_diff = max(
            (abs(float(proposed.get(k, Decimal(0))) - actual.get(k, 0.0)) for k in all_keys),
            default=0.0,
        )
        if set(proposed) == set(actual) and max_diff < drift_threshold:
            retained_drift = True
            proposed = quantize_hk_weights(actual, max_gross)

    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "strategy_version": "hk_etf_mm_gp_v2",
        "cold_start": cold_start,
        "sb_trend_z": round(sb_trend_z, 4),
        "sb_z60": round(sb_z60 or 0.0, 4),
        "acute_shock": acute_shock,
        "sb_bear_gate": sb_bear_gate,
        "shocked": sorted(shocked_syms),
        "selected": selected,
        "held_directional": sorted(selected),
        "aim_weights": {k: round(v, 6) for k, v in sorted(aim_w.items())},
        "retained_via_drift_band": retained_drift,
        "mmf_weight": float(proposed.get(HK_MONEY_ETF, Decimal(0))),
    }
    return proposed, diagnostics


def compute_hk_etf_v2_targets(
    asof_date: date,
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
    *,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    prev_held_directional: frozenset[str] | set[str] | Sequence[str] | None = None,
    is_cold_start: bool | None = None,
    max_gross: Decimal = Decimal("0.94000000"),
    target_count: int = 3,
    hold_buffer_rank: int = 4,
    drift_threshold: float = 0.065,
    vol_target_eq: float = 0.24,
    vol_target_gold: float = 0.20,
    vol_power: float = 2.0,
    max_single_w: float = 0.56,
    single_asset_cap: float = 0.62,
    partial_lam: float = 0.55,
    shock_vol_ratio: float = 1.50,
    shock_r5: float = -0.040,
    entry_sma20_floor: float = -0.015,
    cluster_dedup: bool = True,
    cond_sb_boost: bool = True,
    use_per_asset_vscale: bool = True,
    fast_shock_exit: bool = True,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute Track 4 W1 (`hk_etf_mm_gp_v2_1w`) sleeve weights as of `asof_date` close.

    Implements orthogonal 3-cluster diversification (`max 1` from `{2800.HK, 2828.HK, 3033.HK}` +
    independent `2823.HK` + independent `3081.HK`, residual parked in `3053.HK`), trend-conditioned
    Southbound bonus (`sma20 > 0 & r20 > 0`), per-asset own-shock brake (`vol10/vol60 > 1.50 &
    r5 < -4%`), per-asset Moreira-Muir inverse-variance scaling (`1 / max(vol10, vol20)^2`), and
    Garleanu-Pedersen partial rebalance (`lambda = 0.55`, instant `0.0` exit on shock), strictly
    enforcing `T+1 08:30 HKT <= asof close` CCASS availability.
    """
    sess_up_to = [d for d in all_sessions if d <= asof_date]
    if not sess_up_to or sess_up_to[-1] != asof_date or len(sess_up_to) < 61:
        raise ValueError(f"Insufficient HKEX session history up to {asof_date}")

    prim_series, fb_series = build_southbound_macro_series(
        sess_up_to, next_session, hk_hold_rows, ggt_rows
    )
    sb_trend_z, sb_z60 = lookup_southbound_macro_at_cutoff(
        hk_close_time(asof_date), prim_series, fb_series
    )
    if sb_trend_z is None or not math.isfinite(sb_trend_z):
        raise ValueError(f"Missing Southbound macro trend Z-score on {asof_date}")

    r5: dict[str, float] = {}
    r20: dict[str, float] = {}
    r60: dict[str, float] = {}
    r120: dict[str, float] = {}
    sma20: dict[str, float] = {}
    sma60: dict[str, float] = {}
    vol10: dict[str, float] = {}
    vol20: dict[str, float] = {}
    vol60: dict[str, float] = {}

    for sym in HK_ETF_UNIVERSE:
        closes = [float(bars_by_sym[sym][d].adj_close) for d in sess_up_to]
        rets = [0.0] + [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
        idx = len(closes) - 1
        r5[sym] = closes[idx] / closes[idx - 5] - 1.0
        r20[sym] = closes[idx] / closes[idx - 20] - 1.0
        r60[sym] = closes[idx] / closes[idx - 60] - 1.0
        r120[sym] = closes[idx] / closes[idx - 120] - 1.0 if idx >= 120 else r60[sym]
        sma20[sym] = closes[idx] / statistics.fmean(closes[idx - 19 : idx + 1]) - 1.0
        sma60[sym] = closes[idx] / statistics.fmean(closes[idx - 59 : idx + 1]) - 1.0
        vol10[sym] = statistics.stdev(rets[idx - 9 : idx + 1]) * math.sqrt(252.0)
        vol20[sym] = statistics.stdev(rets[idx - 19 : idx + 1]) * math.sqrt(252.0)
        vol60[sym] = statistics.stdev(rets[idx - 59 : idx + 1]) * math.sqrt(252.0)

    return _compute_hk_etf_v2_from_features(
        asof_date,
        sb_trend_z,
        sb_z60,
        r5,
        r20,
        r60,
        r120,
        sma20,
        sma60,
        vol10,
        vol20,
        vol60,
        actual_sleeve_weights=actual_sleeve_weights,
        prev_held_directional=prev_held_directional,
        is_cold_start=is_cold_start,
        max_gross=max_gross,
        target_count=target_count,
        hold_buffer_rank=hold_buffer_rank,
        drift_threshold=drift_threshold,
        vol_target_eq=vol_target_eq,
        vol_target_gold=vol_target_gold,
        vol_power=vol_power,
        max_single_w=max_single_w,
        single_asset_cap=single_asset_cap,
        partial_lam=partial_lam,
        shock_vol_ratio=shock_vol_ratio,
        shock_r5=shock_r5,
        entry_sma20_floor=entry_sma20_floor,
        cluster_dedup=cluster_dedup,
        cond_sb_boost=cond_sb_boost,
        use_per_asset_vscale=use_per_asset_vscale,
        fast_shock_exit=fast_shock_exit,
    )


def build_hk_etf_v2_evaluator(
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
) -> Any:
    """Build a fast pre-indexed causal evaluator for multi-date `hk_etf_mm_gp_v2_1w` simulation."""
    prim_series, fb_series = build_southbound_macro_series(
        all_sessions, next_session, hk_hold_rows, ggt_rows
    )
    sess_index = {d: i for i, d in enumerate(all_sessions)}
    closes_by_sym: dict[str, list[float]] = {}
    rets_by_sym: dict[str, list[float]] = {}
    for sym in HK_ETF_UNIVERSE:
        c = [float(bars_by_sym[sym][d].adj_close) for d in all_sessions]
        closes_by_sym[sym] = c
        rets_by_sym[sym] = [0.0] + [c[i] / c[i - 1] - 1.0 for i in range(1, len(c))]

    def _eval(
        asof_date: date,
        *,
        actual_sleeve_weights: Mapping[str, float] | None = None,
        prev_held_directional: frozenset[str] | set[str] | Sequence[str] | None = None,
        is_cold_start: bool | None = None,
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        idx = sess_index.get(asof_date)
        if idx is None or idx < 60:
            raise ValueError(f"Insufficient HKEX session history up to {asof_date}")
        sb_trend_z, sb_z60 = lookup_southbound_macro_at_cutoff(
            hk_close_time(asof_date), prim_series, fb_series
        )
        if sb_trend_z is None or not math.isfinite(sb_trend_z):
            raise ValueError(f"Missing Southbound macro trend Z-score on {asof_date}")
        r5: dict[str, float] = {}
        r20: dict[str, float] = {}
        r60: dict[str, float] = {}
        r120: dict[str, float] = {}
        sma20: dict[str, float] = {}
        sma60: dict[str, float] = {}
        vol10: dict[str, float] = {}
        vol20: dict[str, float] = {}
        vol60: dict[str, float] = {}
        for sym in HK_ETF_UNIVERSE:
            c = closes_by_sym[sym]
            r = rets_by_sym[sym]
            r5[sym] = c[idx] / c[idx - 5] - 1.0
            r20[sym] = c[idx] / c[idx - 20] - 1.0
            r60[sym] = c[idx] / c[idx - 60] - 1.0
            r120[sym] = c[idx] / c[idx - 120] - 1.0 if idx >= 120 else r60[sym]
            sma20[sym] = c[idx] / statistics.fmean(c[idx - 19 : idx + 1]) - 1.0
            sma60[sym] = c[idx] / statistics.fmean(c[idx - 59 : idx + 1]) - 1.0
            vol10[sym] = statistics.stdev(r[idx - 9 : idx + 1]) * math.sqrt(252.0)
            vol20[sym] = statistics.stdev(r[idx - 19 : idx + 1]) * math.sqrt(252.0)
            vol60[sym] = statistics.stdev(r[idx - 59 : idx + 1]) * math.sqrt(252.0)
        return _compute_hk_etf_v2_from_features(
            asof_date,
            sb_trend_z,
            sb_z60,
            r5,
            r20,
            r60,
            r120,
            sma20,
            sma60,
            vol10,
            vol20,
            vol60,
            actual_sleeve_weights=actual_sleeve_weights,
            prev_held_directional=prev_held_directional,
            is_cold_start=is_cold_start,
        )

    return _eval
