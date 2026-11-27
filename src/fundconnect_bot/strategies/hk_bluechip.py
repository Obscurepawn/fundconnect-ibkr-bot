"""Standalone implementation of Strategy 4: `hk_southbound_bluechip_v1`."""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from ..config import HK_BENCHMARK_ETF, HK_BLUECHIP_UNIVERSE, HK_TZ
from ..data.calendars import hk_close_time
from ..data.indexone import HkBarRecord
from ..data.tushare import indexone_to_tushare_hk
from .hk_etf import (
    build_southbound_macro_series,
    compute_southbound_macro_at_session,
    lookup_southbound_macro_at_cutoff,
    quantize_hk_weights,
)


def _parse_ymd(ymd: str) -> date:
    return date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]))


def _cross_sectional_zscore(values: Mapping[str, float]) -> dict[str, float]:
    if len(values) < 3:
        return dict.fromkeys(values, 0.0)
    arr = list(values.values())
    mean = statistics.fmean(arr)
    sd = statistics.stdev(arr)
    if sd <= 1e-12:
        return dict.fromkeys(values, 0.0)
    return {k: max(-3.0, min(3.0, (v - mean) / sd)) for k, v in values.items()}


def _compute_residual_momentum_last(
    stock_rets: Sequence[float], mkt_rets: Sequence[float], lookback: int, skip: int
) -> float | None:
    """Blitz, Huij & Martens (2011) residual momentum on the final bar (`t = len - 1`)."""
    t = len(stock_rets) - 1
    if t < lookback:
        return None
    s_win = stock_rets[t - lookback + 1 : t - skip + 1]
    m_win = mkt_rets[t - lookback + 1 : t - skip + 1]
    mean_s = statistics.fmean(s_win)
    mean_m = statistics.fmean(m_win)
    var_m = sum((m - mean_m) ** 2 for m in m_win)
    if var_m <= 1e-14:
        beta = 0.0
    else:
        cov = sum((s - mean_s) * (m - mean_m) for s, m in zip(s_win, m_win, strict=True))
        beta = cov / var_m
    alpha_hat = mean_s - beta * mean_m
    resids = [s - beta * m for s, m in zip(s_win, m_win, strict=True)]
    denom = math.sqrt(sum(r * r for r in resids))
    if denom <= 1e-12 or not math.isfinite(alpha_hat):
        return 0.0
    return sum(resids) / denom


def compute_hk_bluechip_targets(
    asof_date: date,
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
    *,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    prev_regime_scale: float | None = None,
    max_gross: Decimal = Decimal("0.93000000"),
    target_count: int = 7,
    hold_buffer_rank: int = 11,
    max_single_weight: float = 0.165,
    drift_threshold: float = 0.055,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute `hk_southbound_bluechip_v1` sleeve weights as of `asof_date` close.

    When `actual_sleeve_weights` is empty or `None` (cold-start HK sleeve), performs a pure
    Top-7 cross-sectional evaluation. When live IBKR HK blue-chip holdings are passed in on
    subsequent weeks, seamlessly applies Top-11 rank-buffer hysteresis, retained-position
    weight freezing (`<= 3.5%` band), and `5.5%` drift gating.
    """
    sess_up_to = [d for d in all_sessions if d <= asof_date]
    if not sess_up_to or sess_up_to[-1] != asof_date or len(sess_up_to) < 121:
        raise ValueError(f"Insufficient HKEX session history up to {asof_date}")

    extended_sessions = (*sess_up_to, next_session)
    cutoff_hkt = hk_close_time(asof_date)

    sb_trend_z_opt, _ = compute_southbound_macro_at_session(
        asof_date, sess_up_to, next_session, hk_hold_rows, ggt_rows
    )
    sb_trend_z = sb_trend_z_opt or 0.0

    mkt_closes = [float(bars_by_sym[HK_BENCHMARK_ETF][d].adj_close) for d in sess_up_to]
    mkt_rets = [0.0] + [mkt_closes[i] / mkt_closes[i - 1] - 1.0 for i in range(1, len(mkt_closes))]
    mkt_sma60 = mkt_closes[-1] / statistics.fmean(mkt_closes[-60:]) - 1.0
    mkt_sma120 = mkt_closes[-1] / statistics.fmean(mkt_closes[-120:]) - 1.0
    mkt_v10 = statistics.stdev(mkt_rets[-10:]) * math.sqrt(252.0)
    mkt_v20 = statistics.stdev(mkt_rets[-20:]) * math.sqrt(252.0)
    mkt_v60 = statistics.stdev(mkt_rets[-60:]) * math.sqrt(252.0)

    vol_scale = min(1.0, 0.25 / max(mkt_v20, 0.12))
    if (mkt_sma120 < -0.04 and sb_trend_z < -0.40) or (
        mkt_v10 > 1.45 * max(mkt_v60, 0.10) and mkt_sma60 < -0.03
    ):
        regime_scale = 0.50
    elif mkt_sma60 < -0.03 and sb_trend_z < -0.35:
        regime_scale = 0.75
    else:
        regime_scale = 1.0

    eff_prev_regime = 1.0 if prev_regime_scale is None else prev_regime_scale
    regime_changed = abs(regime_scale - eff_prev_regime) >= 0.20

    # Index CCASS rows by canonical 4-digit HK symbol
    ts_to_sym = {indexone_to_tushare_hk(s): s for s in HK_BLUECHIP_UNIVERSE}
    hold_by_sym: dict[str, dict[date, tuple[int, float]]] = defaultdict(dict)
    for row in hk_hold_rows:
        tc = str(row["ts_code"])
        if tc not in ts_to_sym:
            continue
        obs_d = _parse_ymd(str(row["trade_date"]))
        hold_by_sym[ts_to_sym[tc]][obs_d] = (int(row["vol"]), float(row["ratio"]))

    abn5_valid: dict[str, float] = {}
    abn20_valid: dict[str, float] = {}
    persist_valid: dict[str, float] = {}
    mom_valid: dict[str, float] = {}
    vols_valid: dict[str, float] = {}
    sma_valid: dict[str, float] = {}
    crowd_valid: dict[str, float] = {}

    for sym in HK_BLUECHIP_UNIVERSE:
        sym_bars = bars_by_sym.get(sym)
        if not sym_bars or asof_date not in sym_bars:
            continue
        closes = [float(sym_bars[d].adj_close) for d in sess_up_to]
        rets = [0.0] + [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
        r20_val = _compute_residual_momentum_last(rets, mkt_rets, lookback=20, skip=3)
        r60_val = _compute_residual_momentum_last(rets, mkt_rets, lookback=60, skip=3)
        if r20_val is None or r60_val is None:
            continue
        mm = 0.50 * r20_val + 0.50 * r60_val
        s60 = closes[-1] / statistics.fmean(closes[-60:]) - 1.0
        v20 = statistics.stdev(rets[-20:]) * math.sqrt(252.0)

        obs_map = hold_by_sym.get(sym, {})
        if not obs_map:
            continue
        obs_dates_sorted = sorted(obs_map)
        aligned_sessions: list[date] = []
        split_adj_vols: list[float] = []
        ratios: list[float] = []
        split_prices: list[float] = []
        hkd_turnovers: list[float] = []

        for d in sess_up_to:
            pos = bisect_right(obs_dates_sorted, d) - 1
            if pos < 0:
                continue
            obs_d = obs_dates_sorted[pos]
            if (d - obs_d).days > 15:
                continue
            vol_raw, ratio_pct = obs_map[obs_d]
            bar = sym_bars[d]
            split_factor = bar.raw_close / bar.split_adj_close
            aligned_sessions.append(d)
            split_adj_vols.append(float(vol_raw) * split_factor)
            ratios.append(ratio_pct)
            split_prices.append(bar.split_adj_close)
            hkd_turnovers.append(bar.raw_close * bar.volume)

        per_avail: dict[datetime, tuple[float, float, float, float]] = {}
        for idx, d in enumerate(aligned_sessions):
            if idx < 20:
                continue
            next_pos = bisect_right(extended_sessions, d)
            if next_pos >= len(extended_sessions):
                continue
            avail_session = extended_sessions[next_pos]
            avail_dt = datetime.combine(avail_session, time(8, 30), tzinfo=HK_TZ)
            if avail_dt > cutoff_hkt:
                continue
            turn5 = sum(hkd_turnovers[idx - 4 : idx + 1]) + 1.0
            turn20 = sum(hkd_turnovers[idx - 19 : idx + 1]) + 1.0
            abn5 = ((split_adj_vols[idx] - split_adj_vols[idx - 5]) * split_prices[idx - 5]) / turn5
            abn20 = (
                (split_adj_vols[idx] - split_adj_vols[idx - 20]) * split_prices[idx - 20]
            ) / turn20
            persist20 = (
                sum(
                    1
                    for j in range(idx - 19, idx + 1)
                    if ratios[j] > ratios[j - 1] or split_adj_vols[j] > split_adj_vols[j - 1]
                )
                / 20.0
            )
            hist_start = max(0, idx - 251)
            ratio_hist = sorted(ratios[hist_start : idx + 1])
            p85 = ratio_hist[min(len(ratio_hist) - 1, int(0.85 * len(ratio_hist)))]
            rel_jump_5d = (ratios[idx] / ratios[idx - 5] - 1.0) if ratios[idx - 5] > 0.1 else 0.0
            crowded = (
                1.0
                if (len(ratio_hist) >= 60 and ratios[idx] > p85 and rel_jump_5d > 0.10)
                else 0.0
            )
            per_avail[avail_dt] = (abn5, abn20, persist20, crowded)

        if not per_avail:
            continue
        a5, a20, ps, cr = per_avail[max(per_avail)]
        if any(not math.isfinite(x) for x in (a5, a20, ps, mm, s60, v20)):
            continue
        abn5_valid[sym] = a5
        abn20_valid[sym] = a20
        persist_valid[sym] = ps
        mom_valid[sym] = mm
        sma_valid[sym] = s60
        vols_valid[sym] = max(v20, 0.16)
        crowd_valid[sym] = cr

    if len(mom_valid) < 15:
        raise ValueError(f"Insufficient Southbound-eligible HK blue chips on {asof_date}")

    z_a5 = _cross_sectional_zscore(abn5_valid)
    z_a20 = _cross_sectional_zscore(abn20_valid)
    z_ps = _cross_sectional_zscore(persist_valid)
    z_mm = _cross_sectional_zscore(mom_valid)

    composite: dict[str, float] = {}
    for sym in mom_valid:
        flow_z = 0.45 * z_a5[sym] + 0.55 * z_a20[sym]
        composite[sym] = (
            0.45 * flow_z + 0.20 * z_ps[sym] + 0.35 * z_mm[sym] - 0.75 * crowd_valid[sym]
        )

    ranked = sorted(composite, key=lambda s: (-composite[s], s))
    rank_of = {sym: r_idx + 1 for r_idx, sym in enumerate(ranked)}
    gross_budget = float(max_gross) * min(1.0, vol_scale * regime_scale)

    actual = {k: v for k, v in (actual_sleeve_weights or {}).items() if v > 0.0}
    currently_held = {s for s, w in actual.items() if w > 0.02}

    selected: list[str] = []
    for sym in sorted(currently_held, key=lambda s: (rank_of.get(s, 999), s)):
        if (
            sym in rank_of
            and rank_of[sym] <= hold_buffer_rank
            and sma_valid[sym] > -0.025
            and composite[sym] > -0.10
            and len(selected) < target_count
        ):
            selected.append(sym)

    for sym in ranked:
        if len(selected) >= target_count:
            break
        if sym in selected:
            continue
        if composite[sym] > 0.15 and sma_valid[sym] > -0.01:
            selected.append(sym)

    raw_weights: dict[str, float] = {}
    if selected and gross_budget >= 0.12:
        inv_vols = {s: 1.0 / vols_valid[s] for s in selected}
        inv_sum = sum(inv_vols.values())
        effective_budget = min(gross_budget, len(selected) * max_single_weight)
        ideal = {
            s: min(max_single_weight, effective_budget * (inv_vols[s] / inv_sum)) for s in selected
        }
        if actual and not regime_changed:
            retained_frozen = {
                s: actual[s]
                for s in selected
                if s in actual and abs(actual[s] - ideal[s]) <= 0.035
            }
            rem_syms = [s for s in selected if s not in retained_frozen]
            rem_budget = max(0.0, effective_budget - sum(retained_frozen.values()))
            raw_weights.update(retained_frozen)
            if rem_syms and rem_budget > 0.02:
                rem_inv_sum = sum(inv_vols[s] for s in rem_syms)
                for s in rem_syms:
                    raw_weights[s] = min(
                        max_single_weight, rem_budget * (inv_vols[s] / rem_inv_sum)
                    )
        else:
            raw_weights = ideal

    proposed = quantize_hk_weights(raw_weights, max_gross)
    retained_drift = False
    if actual:
        same_set = set(proposed) == set(actual)
        all_keys = set(proposed) | set(actual)
        max_diff = max(
            (abs(float(proposed.get(k, Decimal(0))) - actual.get(k, 0.0)) for k in all_keys),
            default=0.0,
        )
        gross_diff = abs(sum(float(v) for v in proposed.values()) - sum(actual.values()))
        if same_set and max_diff < drift_threshold and gross_diff < 0.07:
            retained_drift = True
            proposed = quantize_hk_weights(actual, max_gross)

    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "cold_start": len(currently_held) == 0,
        "regime_scale": round(regime_scale, 3),
        "vol_scale": round(vol_scale, 3),
        "sb_trend_z": round(sb_trend_z, 4),
        "selected": sorted(proposed),
        "retained_via_drift_band": retained_drift,
    }
    return proposed, diagnostics


# ---------------------------------------------------------------------------
# Track 4 W1 (`hk_bc_l1_gp_v2_1w`): Persistent CCASS + Boyd L1-NTZ + GP
# ---------------------------------------------------------------------------


def _downside_semivol(rets: Sequence[float]) -> float:
    if len(rets) < 2:
        return 0.0
    neg_sq = [min(0.0, r) ** 2 for r in rets]
    return math.sqrt(statistics.fmean(neg_sq)) * math.sqrt(252.0)


def _compute_residual_momentum_at(
    stock_rets: Sequence[float],
    mkt_rets: Sequence[float],
    t: int,
    lookback: int,
    skip: int,
) -> float | None:
    """Blitz, Huij & Martens (2011) residual momentum evaluated strictly at bar index `t`."""
    if t < lookback or t >= len(stock_rets) or t >= len(mkt_rets):
        return None
    s_win = stock_rets[t - lookback + 1 : t - skip + 1]
    m_win = mkt_rets[t - lookback + 1 : t - skip + 1]
    mean_s = statistics.fmean(s_win)
    mean_m = statistics.fmean(m_win)
    var_m = sum((m - mean_m) ** 2 for m in m_win)
    if var_m <= 1e-14:
        beta = 0.0
    else:
        cov = sum((s - mean_s) * (m - mean_m) for s, m in zip(s_win, m_win, strict=True))
        beta = cov / var_m
    alpha_hat = mean_s - beta * mean_m
    resids = [s - beta * m for s, m in zip(s_win, m_win, strict=True)]
    denom = math.sqrt(sum(r * r for r in resids))
    if denom <= 1e-12 or not math.isfinite(alpha_hat):
        return 0.0
    return sum(resids) / denom


def solve_boyd_l1_ntz(
    alphas: Mapping[str, float],
    variances: Mapping[str, float],
    current_weights: Mapping[str, float],
    *,
    gross_budget: float,
    max_single_weight: float,
    gamma: float,
    kappa: float,
    allow_buy: Mapping[str, bool] | None = None,
) -> dict[str, float]:
    """Exact closed-form KKT solver for Boyd et al. (2017) L1-penalized No-Trade Zone optimization.

        max_{0 <= w_i <= w_max, sum w_i <= B}
            sum_i [ alpha_i * w_i - 0.5 * gamma * var_i * w_i^2 - kappa * |w_i - w_cur_i| ]

    For dual multiplier `mu >= 0` on `sum w_i <= B`, each asset obeys the exact No-Trade Zone:
        u_i(mu) = clip((alpha_i - mu - kappa) / (gamma * var_i), 0, w_max)   [buy target]
        l_i(mu) = clip((alpha_i - mu + kappa) / (gamma * var_i), 0, w_max)   [sell target]
        w_i*(mu) = clip(w_cur_i, u_i(mu), l_i(mu))                           [exact NTZ]
    Solved deterministically to 1e-12 precision via 55-step 1D bisection on `mu >= 0`.
    """
    if gross_budget <= 1e-6 or not alphas:
        return {}

    syms = sorted(alphas)
    slopes = {s: max(1e-6, gamma * variances[s]) for s in syms}

    def _eval_weights(mu: float) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in syms:
            w_cur = current_weights.get(s, 0.0)
            v = slopes[s]
            a = alphas[s]
            can_buy = True if allow_buy is None else allow_buy.get(s, True)
            u = min(max_single_weight, max(0.0, (a - mu - kappa) / v))
            l_val = min(max_single_weight, max(0.0, (a - mu + kappa) / v))
            if not can_buy:
                u = min(u, w_cur)
            if w_cur < u:
                w = u
            elif w_cur > l_val:
                w = l_val
            else:
                w = min(max_single_weight, w_cur)
            if w > 1e-9:
                out[s] = w
        return out

    w0 = _eval_weights(0.0)
    if sum(w0.values()) <= gross_budget + 1e-12:
        return w0

    lo = 0.0
    hi = max(alphas[s] + kappa for s in syms) + 1.0
    for _ in range(55):
        mid = 0.5 * (lo + hi)
        if sum(_eval_weights(mid).values()) > gross_budget:
            lo = mid
        else:
            hi = mid
    return _eval_weights(hi)


def _compute_ccass_v2_tuple_at_idx(
    idx: int,
    split_adj_vols: Sequence[float],
    ratios: Sequence[float],
    split_prices: Sequence[float],
    adj_closes: Sequence[float],
    hkd_turnovers: Sequence[float],
    dflows: Sequence[float],
    rets_cc: Sequence[float],
) -> tuple[float, float, float, float, float]:
    """Compute `(sb_flow_tstat_20d, sb_ratio_z60, sb_persist_60d, sb_flow_to_vol_20d, sb_crowded_v2)`."""
    turn20 = sum(hkd_turnovers[idx - 19 : idx + 1]) + 1.0
    abn20 = ((split_adj_vols[idx] - split_adj_vols[idx - 20]) * split_prices[idx - 20]) / turn20

    if idx >= 60:
        persist60 = (
            sum(
                1
                for j in range(idx - 59, idx + 1)
                if ratios[j] > ratios[j - 1] or split_adj_vols[j] > split_adj_vols[j - 1]
            )
            / 60.0
        )
        rwin60 = ratios[idx - 59 : idx + 1]
        rsd = statistics.stdev(rwin60)
        ratio_z60 = (
            max(-3.0, min(3.0, (ratios[idx] - statistics.fmean(rwin60)) / rsd))
            if rsd > 1e-12
            else 0.0
        )
    else:
        persist60 = (
            sum(
                1
                for j in range(idx - 19, idx + 1)
                if ratios[j] > ratios[j - 1] or split_adj_vols[j] > split_adj_vols[j - 1]
            )
            / 20.0
        )
        rwin = ratios[max(0, idx - 19) : idx + 1]
        rsd = statistics.stdev(rwin) if len(rwin) > 2 else 0.0
        ratio_z60 = (
            max(-3.0, min(3.0, (ratios[idx] - statistics.fmean(rwin)) / rsd))
            if rsd > 1e-12
            else 0.0
        )

    w20 = dflows[idx - 19 : idx + 1]
    wsd = statistics.stdev(w20)
    flow_tstat20 = max(-3.0, min(3.0, statistics.fmean(w20) / wsd)) if wsd > 1e-12 else 0.0

    vol20_cc = statistics.stdev(rets_cc[idx - 19 : idx + 1]) * math.sqrt(252.0)
    flow_to_vol20 = abn20 / max(vol20_cc, 0.15)
    ret20_cc = adj_closes[idx] / adj_closes[idx - 20] - 1.0

    hist_start = max(0, idx - 251)
    ratio_hist = sorted(ratios[hist_start : idx + 1])
    p80 = ratio_hist[min(len(ratio_hist) - 1, int(0.80 * len(ratio_hist)))]
    rel_jump_5d = (ratios[idx] / ratios[idx - 5] - 1.0) if ratios[idx - 5] > 0.1 else 0.0
    crowded_v2 = 0.0
    if len(ratio_hist) >= 60 and ratios[idx] > p80:
        if rel_jump_5d > 0.08:
            crowded_v2 += min(1.0, (rel_jump_5d - 0.08) / 0.10)
        if ret20_cc > 0.22:
            crowded_v2 += min(1.0, (ret20_cc - 0.22) / 0.15)
    crowded_v2 = min(1.5, crowded_v2)

    return flow_tstat20, ratio_z60, persist60, flow_to_vol20, crowded_v2


def _build_bluechip_ccass_v2_index(
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[list[datetime], list[tuple[float, float, float, float, float]]]]:
    """Pre-index strictly PIT T+1 08:30 HKT CCASS v2 feature timelines per blue-chip stock."""
    extended_sessions = (*all_sessions, next_session)
    ts_to_sym = {indexone_to_tushare_hk(s): s for s in HK_BLUECHIP_UNIVERSE}
    hold_by_sym: dict[str, dict[date, tuple[int, float]]] = defaultdict(dict)
    for row in hk_hold_rows:
        tc = str(row["ts_code"])
        if tc not in ts_to_sym:
            continue
        obs_d = _parse_ymd(str(row["trade_date"]))
        hold_by_sym[ts_to_sym[tc]][obs_d] = (int(row["vol"]), float(row["ratio"]))

    indexed: dict[str, tuple[list[datetime], list[tuple[float, float, float, float, float]]]] = {}
    for sym in HK_BLUECHIP_UNIVERSE:
        obs_map = hold_by_sym.get(sym, {})
        sym_bars = bars_by_sym.get(sym)
        if not obs_map or not sym_bars:
            continue
        obs_dates_sorted = sorted(obs_map)
        aligned_sessions: list[date] = []
        split_adj_vols: list[float] = []
        ratios: list[float] = []
        split_prices: list[float] = []
        adj_closes: list[float] = []
        hkd_turnovers: list[float] = []

        for d in all_sessions:
            if d not in sym_bars:
                continue
            pos = bisect_right(obs_dates_sorted, d) - 1
            if pos < 0:
                continue
            obs_d = obs_dates_sorted[pos]
            if (d - obs_d).days > 15:
                continue
            vol_raw, ratio_pct = obs_map[obs_d]
            bar = sym_bars[d]
            split_factor = bar.raw_close / bar.split_adj_close if bar.split_adj_close > 0 else 1.0
            aligned_sessions.append(d)
            split_adj_vols.append(float(vol_raw) * split_factor)
            ratios.append(ratio_pct)
            split_prices.append(bar.split_adj_close)
            adj_closes.append(float(bar.adj_close))
            hkd_turnovers.append(bar.raw_close * bar.volume)

        if len(aligned_sessions) <= 20:
            continue

        dflows: list[float] = [0.0]
        rets_cc: list[float] = [0.0]
        for j in range(1, len(aligned_sessions)):
            df = ((split_adj_vols[j] - split_adj_vols[j - 1]) * split_prices[j - 1]) / (
                hkd_turnovers[j] + 1.0
            )
            dflows.append(max(-0.5, min(0.5, df)))
            rets_cc.append(adj_closes[j] / adj_closes[j - 1] - 1.0)

        per_avail: dict[datetime, tuple[float, float, float, float, float]] = {}
        for idx, d in enumerate(aligned_sessions):
            if idx < 20:
                continue
            next_pos = bisect_right(extended_sessions, d)
            if next_pos >= len(extended_sessions):
                continue
            avail_dt = datetime.combine(extended_sessions[next_pos], time(8, 30), tzinfo=HK_TZ)
            per_avail[avail_dt] = _compute_ccass_v2_tuple_at_idx(
                idx,
                split_adj_vols,
                ratios,
                split_prices,
                adj_closes,
                hkd_turnovers,
                dflows,
                rets_cc,
            )

        if per_avail:
            dts = sorted(per_avail)
            vals = [per_avail[dt] for dt in dts]
            indexed[sym] = (dts, vals)
    return indexed


def _compute_hk_bluechip_v2_from_features(
    asof_date: date,
    *,
    sb_trend_z: float,
    mkt_sma20: float,
    mkt_sma60: float,
    mkt_v10: float,
    mkt_v20: float,
    mkt_v60: float,
    mkt_dv20: float,
    mkt_r5: float,
    ts_v: Mapping[str, float],
    rz_v: Mapping[str, float],
    p60_v: Mapping[str, float],
    f2v_v: Mapping[str, float],
    mom_v: Mapping[str, float],
    dd_v: Mapping[str, float],
    s60_v: Mapping[str, float],
    risk_v: Mapping[str, float],
    cr_v: Mapping[str, float],
    actual_sleeve_weights: Mapping[str, float] | None = None,
    is_cold_start: bool | None = None,
    max_gross: Decimal = Decimal("0.92000000"),
    max_single_weight: float = 0.14,
    gamma: float = 40.0,
    kappa: float = 0.50,
    partial_lambda: float = 0.50,
    target_mkt_vol: float = 0.22,
    w_flow: float = 0.45,
    w_mom: float = 0.35,
    w_near_hi: float = 0.20,
    w_crowd: float = 0.65,
    min_trade_delta: float = 0.025,
    min_pos_weight: float = 0.025,
    drift_threshold: float = 0.045,
    bear_budget_mult: float = 0.65,
    shock_budget_mult: float = 0.35,
    entry_sma60_floor: float = -0.02,
    hold_sma60_floor: float = -0.06,
    alpha_bias: float = -0.20,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Core `hk_bc_l1_gp_v2_1w` Boyd L1-NTZ + Garleanu-Pedersen optimizer."""
    if len(mom_v) < 15:
        raise ValueError(f"Insufficient Southbound-eligible HK blue chips on {asof_date}")

    z_ts = _cross_sectional_zscore(ts_v)
    z_rz = _cross_sectional_zscore(rz_v)
    z_p60 = _cross_sectional_zscore(p60_v)
    z_f2v = _cross_sectional_zscore(f2v_v)
    z_mom = _cross_sectional_zscore(mom_v)
    z_dd = _cross_sectional_zscore(dd_v)

    alphas: dict[str, float] = {}
    variances: dict[str, float] = {}
    allow_buy: dict[str, bool] = {}
    for sym in mom_v:
        flow_z = 0.30 * z_ts[sym] + 0.25 * z_rz[sym] + 0.25 * z_p60[sym] + 0.20 * z_f2v[sym]
        sc = (
            w_flow * flow_z
            + w_mom * z_mom[sym]
            + w_near_hi * z_dd[sym]
            - w_crowd * cr_v[sym]
        )
        if s60_v[sym] < hold_sma60_floor:
            sc -= 0.75
        alphas[sym] = sc + alpha_bias
        variances[sym] = risk_v[sym] ** 2
        allow_buy[sym] = s60_v[sym] > entry_sma60_floor and dd_v[sym] > -0.14

    eff_mkt_vol = max(mkt_v20, 1.30 * mkt_dv20, 0.12)
    vol_scale = min(1.0, target_mkt_vol / eff_mkt_vol)

    acute_shock = mkt_v10 > 1.40 * max(mkt_v60, 0.10) and mkt_r5 < -0.035
    bear_trend = mkt_sma60 < -0.02 and mkt_sma20 < -0.01
    sb_bear = mkt_sma60 < -0.02 and sb_trend_z < -0.35

    if acute_shock:
        regime_mult = shock_budget_mult
    elif bear_trend or sb_bear:
        regime_mult = bear_budget_mult
    else:
        regime_mult = 1.0

    gross_budget = float(max_gross) * min(1.0, vol_scale * regime_mult)
    actual = {
        k: float(v)
        for k, v in (actual_sleeve_weights or {}).items()
        if math.isfinite(float(v)) and float(v) > 0.0
    }
    cold_start = is_cold_start if is_cold_start is not None else (not actual)

    for sym in list(actual):
        if sym not in alphas:
            alphas[sym] = -3.0
            variances[sym] = 0.25**2
            allow_buy[sym] = False

    opt_w = solve_boyd_l1_ntz(
        alphas,
        variances,
        actual,
        gross_budget=gross_budget,
        max_single_weight=max_single_weight,
        gamma=gamma,
        kappa=kappa,
        allow_buy=allow_buy,
    )

    if partial_lambda < 0.999 and not cold_start:
        blended: dict[str, float] = {}
        for sym in set(opt_w) | set(actual):
            bw = (1.0 - partial_lambda) * actual.get(sym, 0.0) + partial_lambda * opt_w.get(
                sym, 0.0
            )
            if bw > 1e-6:
                blended[sym] = bw
        opt_w = blended

    final_w: dict[str, float] = {}
    for sym in sorted(set(opt_w) | set(actual)):
        w_cur = actual.get(sym, 0.0)
        w_new = opt_w.get(sym, 0.0)
        if w_new < min_pos_weight:
            w_new = (
                w_cur
                if w_cur >= min_pos_weight and w_new >= 0.5 * min_pos_weight
                else 0.0
            )
        elif w_cur > 0.0 and abs(w_new - w_cur) < min_trade_delta:
            w_new = w_cur
        if w_new >= min_pos_weight:
            final_w[sym] = min(max_single_weight, w_new)

    tot_w = sum(final_w.values())
    cap_f = float(max_gross)
    if tot_w > cap_f:
        scale = cap_f / tot_w
        final_w = {s: w * scale for s, w in final_w.items()}

    proposed = quantize_hk_weights(final_w, max_gross)
    retained_drift = False
    if not cold_start:
        all_keys = set(proposed) | set(actual)
        max_diff = max(
            (abs(float(proposed.get(k, Decimal(0))) - actual.get(k, 0.0)) for k in all_keys),
            default=0.0,
        )
        gross_diff = abs(sum(float(v) for v in proposed.values()) - sum(actual.values()))
        if set(proposed) == set(actual) and max_diff < drift_threshold and gross_diff < 0.06:
            retained_drift = True
            proposed = quantize_hk_weights(actual, max_gross)

    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "strategy_version": "hk_bc_l1_gp_v2",
        "cold_start": cold_start,
        "gross_budget": round(gross_budget, 4),
        "regime_mult": round(regime_mult, 3),
        "vol_scale": round(vol_scale, 3),
        "acute_shock": acute_shock,
        "sb_trend_z": round(sb_trend_z, 4),
        "n_pos": len(proposed),
        "selected": sorted(proposed),
        "retained_via_drift_band": retained_drift,
    }
    return proposed, diagnostics


def compute_hk_bluechip_v2_targets(
    asof_date: date,
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
    *,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    is_cold_start: bool | None = None,
    max_gross: Decimal = Decimal("0.92000000"),
    max_single_weight: float = 0.14,
    gamma: float = 40.0,
    kappa: float = 0.50,
    partial_lambda: float = 0.50,
    target_mkt_vol: float = 0.22,
    w_flow: float = 0.45,
    w_mom: float = 0.35,
    w_near_hi: float = 0.20,
    w_crowd: float = 0.65,
    min_trade_delta: float = 0.025,
    min_pos_weight: float = 0.025,
    drift_threshold: float = 0.045,
    bear_budget_mult: float = 0.65,
    shock_budget_mult: float = 0.35,
    entry_sma60_floor: float = -0.02,
    hold_sma60_floor: float = -0.06,
    alpha_bias: float = -0.20,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute Track 4 W1 (`hk_bc_l1_gp_v2_1w`) sleeve weights as of `asof_date` close.

    Combines persistent CCASS institutional flow (`sb_flow_tstat_20d`, `sb_ratio_z60`,
    `sb_persist_60d`, `sb_flow_to_vol_20d`, strictly `T+1 08:30 HKT <= asof close`) with
    multi-horizon residual momentum (`res_mom_20d` + `res_mom_120d`), 60d high proximity
    (`dd60_ratio`), and continuous crowding penalty (`sb_crowded_v2`), solved via exact
    closed-form KKT Boyd L1 No-Trade Zone (`w_max=0.14`, `gamma=40`, `kappa=0.50`),
    Garleanu-Pedersen partial rebalance (`lambda=0.50`), and a `2.5%` micro-trade filter.
    """
    sess_up_to = [d for d in all_sessions if d <= asof_date]
    if not sess_up_to or sess_up_to[-1] != asof_date or len(sess_up_to) < 61:
        raise ValueError(f"Insufficient HKEX session history up to {asof_date}")

    cutoff_hkt = hk_close_time(asof_date)
    prim_series, fb_series = build_southbound_macro_series(
        sess_up_to, next_session, hk_hold_rows, ggt_rows
    )
    sb_trend_z_opt, _ = lookup_southbound_macro_at_cutoff(cutoff_hkt, prim_series, fb_series)
    sb_trend_z = sb_trend_z_opt if sb_trend_z_opt is not None else 0.0

    mkt_closes = [float(bars_by_sym[HK_BENCHMARK_ETF][d].adj_close) for d in sess_up_to]
    mkt_rets = [0.0] + [mkt_closes[i] / mkt_closes[i - 1] - 1.0 for i in range(1, len(mkt_closes))]
    mkt_sma20 = mkt_closes[-1] / statistics.fmean(mkt_closes[-20:]) - 1.0
    mkt_sma60 = mkt_closes[-1] / statistics.fmean(mkt_closes[-60:]) - 1.0
    mkt_v10 = statistics.stdev(mkt_rets[-10:]) * math.sqrt(252.0)
    mkt_v20 = statistics.stdev(mkt_rets[-20:]) * math.sqrt(252.0)
    mkt_v60 = statistics.stdev(mkt_rets[-60:]) * math.sqrt(252.0)
    mkt_dv20 = _downside_semivol(mkt_rets[-20:])
    mkt_r5 = mkt_closes[-1] / mkt_closes[-6] - 1.0

    extended_sessions = (*sess_up_to, next_session)
    ts_to_sym = {indexone_to_tushare_hk(s): s for s in HK_BLUECHIP_UNIVERSE}
    hold_by_sym: dict[str, dict[date, tuple[int, float]]] = defaultdict(dict)
    for row in hk_hold_rows:
        tc = str(row["ts_code"])
        if tc not in ts_to_sym:
            continue
        obs_d = _parse_ymd(str(row["trade_date"]))
        hold_by_sym[ts_to_sym[tc]][obs_d] = (int(row["vol"]), float(row["ratio"]))

    ts_v: dict[str, float] = {}
    rz_v: dict[str, float] = {}
    p60_v: dict[str, float] = {}
    f2v_v: dict[str, float] = {}
    mom_v: dict[str, float] = {}
    dd_v: dict[str, float] = {}
    s60_v: dict[str, float] = {}
    risk_v: dict[str, float] = {}
    cr_v: dict[str, float] = {}

    last_t = len(sess_up_to) - 1
    for sym in HK_BLUECHIP_UNIVERSE:
        sym_bars = bars_by_sym.get(sym)
        if not sym_bars or asof_date not in sym_bars:
            continue
        if any(d not in sym_bars for d in sess_up_to):
            continue
        closes = [float(sym_bars[d].adj_close) for d in sess_up_to]
        rets = [0.0] + [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
        rm20 = _compute_residual_momentum_at(rets, mkt_rets, last_t, lookback=20, skip=3)
        rm60 = _compute_residual_momentum_at(rets, mkt_rets, last_t, lookback=60, skip=3)
        rm120 = (
            _compute_residual_momentum_at(rets, mkt_rets, last_t, lookback=120, skip=5)
            if last_t >= 120
            else rm60
        )
        if rm20 is None or rm60 is None:
            continue
        rm120_eff = rm120 if rm120 is not None else rm60
        mm = 0.50 * rm20 + 0.50 * rm120_eff
        dd60 = closes[-1] / max(closes[-60:]) - 1.0
        s60 = closes[-1] / statistics.fmean(closes[-60:]) - 1.0
        v20 = statistics.stdev(rets[-20:]) * math.sqrt(252.0)
        v60 = statistics.stdev(rets[-60:]) * math.sqrt(252.0)
        dv60 = _downside_semivol(rets[-60:])

        obs_map = hold_by_sym.get(sym, {})
        if not obs_map:
            continue
        obs_dates_sorted = sorted(obs_map)
        aligned_sessions: list[date] = []
        split_adj_vols: list[float] = []
        ratios: list[float] = []
        split_prices: list[float] = []
        adj_closes: list[float] = []
        hkd_turnovers: list[float] = []

        for d in sess_up_to:
            pos = bisect_right(obs_dates_sorted, d) - 1
            if pos < 0:
                continue
            obs_d = obs_dates_sorted[pos]
            if (d - obs_d).days > 15:
                continue
            vol_raw, ratio_pct = obs_map[obs_d]
            bar = sym_bars[d]
            split_factor = bar.raw_close / bar.split_adj_close if bar.split_adj_close > 0 else 1.0
            aligned_sessions.append(d)
            split_adj_vols.append(float(vol_raw) * split_factor)
            ratios.append(ratio_pct)
            split_prices.append(bar.split_adj_close)
            adj_closes.append(float(bar.adj_close))
            hkd_turnovers.append(bar.raw_close * bar.volume)

        if len(aligned_sessions) <= 20:
            continue

        # Locate latest strictly PIT-available aligned index (avail_dt <= cutoff_hkt)
        best_idx: int | None = None
        best_avail: datetime | None = None
        for idx, d in enumerate(aligned_sessions):
            if idx < 20:
                continue
            next_pos = bisect_right(extended_sessions, d)
            if next_pos >= len(extended_sessions):
                continue
            avail_dt = datetime.combine(extended_sessions[next_pos], time(8, 30), tzinfo=HK_TZ)
            if avail_dt <= cutoff_hkt and (best_avail is None or avail_dt >= best_avail):
                best_avail = avail_dt
                best_idx = idx

        if best_idx is None:
            continue

        dflows: list[float] = [0.0]
        rets_cc: list[float] = [0.0]
        for j in range(1, best_idx + 1):
            df = ((split_adj_vols[j] - split_adj_vols[j - 1]) * split_prices[j - 1]) / (
                hkd_turnovers[j] + 1.0
            )
            dflows.append(max(-0.5, min(0.5, df)))
            rets_cc.append(adj_closes[j] / adj_closes[j - 1] - 1.0)

        tstat20, ratio_z60, persist60, flow_to_vol20, crowded_v2 = _compute_ccass_v2_tuple_at_idx(
            best_idx,
            split_adj_vols,
            ratios,
            split_prices,
            adj_closes,
            hkd_turnovers,
            dflows,
            rets_cc,
        )
        if any(
            not math.isfinite(x)
            for x in (tstat20, ratio_z60, persist60, flow_to_vol20, mm, dd60, s60, v20, v60, dv60)
        ):
            continue

        ts_v[sym] = tstat20
        rz_v[sym] = ratio_z60
        p60_v[sym] = persist60
        f2v_v[sym] = flow_to_vol20
        mom_v[sym] = mm
        dd_v[sym] = dd60
        s60_v[sym] = s60
        risk_v[sym] = max(v60, v20, 1.35 * dv60, 0.16)
        cr_v[sym] = crowded_v2

    return _compute_hk_bluechip_v2_from_features(
        asof_date,
        sb_trend_z=sb_trend_z,
        mkt_sma20=mkt_sma20,
        mkt_sma60=mkt_sma60,
        mkt_v10=mkt_v10,
        mkt_v20=mkt_v20,
        mkt_v60=mkt_v60,
        mkt_dv20=mkt_dv20,
        mkt_r5=mkt_r5,
        ts_v=ts_v,
        rz_v=rz_v,
        p60_v=p60_v,
        f2v_v=f2v_v,
        mom_v=mom_v,
        dd_v=dd_v,
        s60_v=s60_v,
        risk_v=risk_v,
        cr_v=cr_v,
        actual_sleeve_weights=actual_sleeve_weights,
        is_cold_start=is_cold_start,
        max_gross=max_gross,
        max_single_weight=max_single_weight,
        gamma=gamma,
        kappa=kappa,
        partial_lambda=partial_lambda,
        target_mkt_vol=target_mkt_vol,
        w_flow=w_flow,
        w_mom=w_mom,
        w_near_hi=w_near_hi,
        w_crowd=w_crowd,
        min_trade_delta=min_trade_delta,
        min_pos_weight=min_pos_weight,
        drift_threshold=drift_threshold,
        bear_budget_mult=bear_budget_mult,
        shock_budget_mult=shock_budget_mult,
        entry_sma60_floor=entry_sma60_floor,
        hold_sma60_floor=hold_sma60_floor,
        alpha_bias=alpha_bias,
    )


def build_hk_bluechip_v2_evaluator(
    all_sessions: Sequence[date],
    next_session: date,
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
    hk_hold_rows: Sequence[Mapping[str, Any]],
    ggt_rows: Sequence[Mapping[str, Any]],
) -> Any:
    """Build a fast pre-indexed causal evaluator for multi-date `hk_bc_l1_gp_v2_1w` simulation."""
    prim_series, fb_series = build_southbound_macro_series(
        all_sessions, next_session, hk_hold_rows, ggt_rows
    )
    ccass_index = _build_bluechip_ccass_v2_index(
        all_sessions, next_session, bars_by_sym, hk_hold_rows
    )
    sess_index = {d: i for i, d in enumerate(all_sessions)}

    mkt_closes = [float(bars_by_sym[HK_BENCHMARK_ETF][d].adj_close) for d in all_sessions]
    mkt_rets = [0.0] + [mkt_closes[i] / mkt_closes[i - 1] - 1.0 for i in range(1, len(mkt_closes))]

    closes_by_sym: dict[str, list[float]] = {}
    rets_by_sym: dict[str, list[float]] = {}
    for sym in HK_BLUECHIP_UNIVERSE:
        sym_bars = bars_by_sym.get(sym)
        if not sym_bars or any(d not in sym_bars for d in all_sessions):
            continue
        c = [float(sym_bars[d].adj_close) for d in all_sessions]
        closes_by_sym[sym] = c
        rets_by_sym[sym] = [0.0] + [c[i] / c[i - 1] - 1.0 for i in range(1, len(c))]

    def _eval(
        asof_date: date,
        *,
        actual_sleeve_weights: Mapping[str, float] | None = None,
        is_cold_start: bool | None = None,
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        t = sess_index.get(asof_date)
        if t is None or t < 60:
            raise ValueError(f"Insufficient HKEX session history up to {asof_date}")
        cutoff_hkt = hk_close_time(asof_date)
        sb_trend_z_opt, _ = lookup_southbound_macro_at_cutoff(cutoff_hkt, prim_series, fb_series)
        sb_trend_z = sb_trend_z_opt if sb_trend_z_opt is not None else 0.0

        mkt_sma20 = mkt_closes[t] / statistics.fmean(mkt_closes[t - 19 : t + 1]) - 1.0
        mkt_sma60 = mkt_closes[t] / statistics.fmean(mkt_closes[t - 59 : t + 1]) - 1.0
        mkt_v10 = statistics.stdev(mkt_rets[t - 9 : t + 1]) * math.sqrt(252.0)
        mkt_v20 = statistics.stdev(mkt_rets[t - 19 : t + 1]) * math.sqrt(252.0)
        mkt_v60 = statistics.stdev(mkt_rets[t - 59 : t + 1]) * math.sqrt(252.0)
        mkt_dv20 = _downside_semivol(mkt_rets[t - 19 : t + 1])
        mkt_r5 = mkt_closes[t] / mkt_closes[t - 5] - 1.0

        ts_v: dict[str, float] = {}
        rz_v: dict[str, float] = {}
        p60_v: dict[str, float] = {}
        f2v_v: dict[str, float] = {}
        mom_v: dict[str, float] = {}
        dd_v: dict[str, float] = {}
        s60_v: dict[str, float] = {}
        risk_v: dict[str, float] = {}
        cr_v: dict[str, float] = {}

        for sym in HK_BLUECHIP_UNIVERSE:
            c = closes_by_sym.get(sym)
            r = rets_by_sym.get(sym)
            cc = ccass_index.get(sym)
            if c is None or r is None or cc is None:
                continue
            dts, vals = cc
            pos = bisect_right(dts, cutoff_hkt) - 1
            if pos < 0:
                continue
            tstat20, ratio_z60, persist60, flow_to_vol20, crowded_v2 = vals[pos]
            rm20 = _compute_residual_momentum_at(r, mkt_rets, t, lookback=20, skip=3)
            rm60 = _compute_residual_momentum_at(r, mkt_rets, t, lookback=60, skip=3)
            rm120 = (
                _compute_residual_momentum_at(r, mkt_rets, t, lookback=120, skip=5)
                if t >= 120
                else rm60
            )
            if rm20 is None or rm60 is None:
                continue
            mm = 0.50 * rm20 + 0.50 * (rm120 if rm120 is not None else rm60)
            dd60 = c[t] / max(c[t - 59 : t + 1]) - 1.0
            s60 = c[t] / statistics.fmean(c[t - 59 : t + 1]) - 1.0
            v20 = statistics.stdev(r[t - 19 : t + 1]) * math.sqrt(252.0)
            v60 = statistics.stdev(r[t - 59 : t + 1]) * math.sqrt(252.0)
            dv60 = _downside_semivol(r[t - 59 : t + 1])
            if any(
                not math.isfinite(x)
                for x in (
                    tstat20,
                    ratio_z60,
                    persist60,
                    flow_to_vol20,
                    mm,
                    dd60,
                    s60,
                    v20,
                    v60,
                    dv60,
                )
            ):
                continue
            ts_v[sym] = tstat20
            rz_v[sym] = ratio_z60
            p60_v[sym] = persist60
            f2v_v[sym] = flow_to_vol20
            mom_v[sym] = mm
            dd_v[sym] = dd60
            s60_v[sym] = s60
            risk_v[sym] = max(v60, v20, 1.35 * dv60, 0.16)
            cr_v[sym] = crowded_v2

        return _compute_hk_bluechip_v2_from_features(
            asof_date,
            sb_trend_z=sb_trend_z,
            mkt_sma20=mkt_sma20,
            mkt_sma60=mkt_sma60,
            mkt_v10=mkt_v10,
            mkt_v20=mkt_v20,
            mkt_v60=mkt_v60,
            mkt_dv20=mkt_dv20,
            mkt_r5=mkt_r5,
            ts_v=ts_v,
            rz_v=rz_v,
            p60_v=p60_v,
            f2v_v=f2v_v,
            mom_v=mom_v,
            dd_v=dd_v,
            s60_v=s60_v,
            risk_v=risk_v,
            cr_v=cr_v,
            actual_sleeve_weights=actual_sleeve_weights,
            is_cold_start=is_cold_start,
        )

    return _eval
