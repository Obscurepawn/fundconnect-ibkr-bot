"""Standalone implementations of US Macro All-Weather (`v1` legacy + `v4_rp_sbc` Staggered 2W)."""

from __future__ import annotations

import itertools
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Literal

from ..config import US_MACRO_ETFS, US_MACRO_V4_ACTIVE_ETFS
from ..data.calendars import next_market_session, us_close_and_cutoff, week_end_sessions
from ..data.indexone import UsBarRecord

WEIGHT_QUANT = Decimal("0.00000001")
INVESTED_BUDGET = Decimal("0.97500000")
CORE_SLEEVES: tuple[str, ...] = ("QQQ.US", "SCHD.US", "GLD.US", "IEF.US")
CHINA_CANDIDATES: tuple[str, ...] = ("KWEB.US", "ASHR.US")
EQ_CORR_PEERS: tuple[str, ...] = ("QQQ.US", "SCHD.US")
EQ_CORR_MIN_OBS = 30
EQ_CORR_CLIP_LOW = 0.35
EQ_CORR_CLIP_HIGH = 0.98
EQ_CORR_FALLBACK_QQQ = 0.85
EQ_CORR_FALLBACK_SCHD = 0.65
CRYPTO_PUB_LAG = timedelta(minutes=15)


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


def _zscore_trailing(values: Sequence[float], window: int = 60, min_obs: int = 15) -> float | None:
    sub = values[-window:]
    if len(sub) < min_obs:
        return None
    sd = statistics.stdev(sub)
    if sd <= 1e-12:
        return 0.0
    return (sub[-1] - statistics.fmean(sub)) / sd


def _latest_crypto_features(
    crypto_rows: Sequence[Mapping[str, Any]],
    cutoff_utc: datetime,
) -> tuple[float | None, float | None]:
    """Compute causal Cryptoracle `(emo_z, attn_sent)` strictly available `<= cutoff_utc`."""
    sorted_rows = sorted(crypto_rows, key=lambda r: r["period_end"])
    net_sents: list[float] = []
    log_interacts: list[float] = []
    interact_chg5s: list[float] = []
    latest_emo: float | None = None
    latest_attn: float | None = None

    for r in sorted_rows:
        period_end: datetime = r["period_end"].astimezone(UTC)
        avail_utc = period_end + CRYPTO_PUB_LAG
        emo_z = float(r["emo_z"])
        ns = float(r["net_sentiment"])
        li = math.log1p(float(r["interaction_count"]))
        net_sents.append(ns)
        log_interacts.append(li)
        ns_z60 = _zscore_trailing(net_sents, window=60, min_obs=15)
        if len(log_interacts) >= 6:
            interact_chg5s.append(li - log_interacts[-6])
        ic_z60 = _zscore_trailing(interact_chg5s, window=60, min_obs=15)
        attn_sent = (
            0.40 * emo_z + 0.30 * ns_z60 + 0.30 * ic_z60
            if (ns_z60 is not None and ic_z60 is not None)
            else 0.50 * emo_z + 0.50 * (ns * 2.0)
        )
        if avail_utc <= cutoff_utc:
            latest_emo = emo_z
            latest_attn = attn_sent

    return latest_emo, latest_attn


def compute_us_macro_targets(
    asof_date: date,
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    crypto_rows: Sequence[Mapping[str, Any]],
    *,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    prev_active_regime: frozenset[str] | None = None,
    drift_band: float = 0.05,
    ibit_cap: float = 0.12,
    china_cap: float = 0.08,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute `us_macro_allweather_v1` sleeve weights as of `asof_date` close."""
    shy_bars = [b for b in eod_by_symbol.get("SHY.US", ()) if b.session <= asof_date]
    if not shy_bars or shy_bars[-1].session != asof_date:
        raise ValueError(f"SHY.US lacks EOD bar on {asof_date}")

    _, cutoff_utc = us_close_and_cutoff(asof_date)

    vaa: dict[str, float | None] = {}
    r20: dict[str, float | None] = {}
    r21: dict[str, float | None] = {}
    r63: dict[str, float | None] = {}
    sma50: dict[str, float | None] = {}
    sma100: dict[str, float | None] = {}
    sma200: dict[str, float | None] = {}
    v10: dict[str, float | None] = {}
    v20: dict[str, float | None] = {}
    v60: dict[str, float | None] = {}
    active_syms: set[str] = set()

    for sym in US_MACRO_ETFS:
        bars = [b for b in eod_by_symbol.get(sym, ()) if b.session <= asof_date]
        if not bars or bars[-1].session != asof_date:
            continue
        active_syms.add(sym)
        closes_hist = [b.adj_close for b in bars]
        c = closes_hist[-1]
        n_h = len(closes_hist)
        ret20 = c / closes_hist[-21] - 1.0 if n_h >= 21 else None
        ret21 = c / closes_hist[-22] - 1.0 if n_h >= 22 else None
        ret63 = c / closes_hist[-64] - 1.0 if n_h >= 64 else None
        ret126 = c / closes_hist[-127] - 1.0 if n_h >= 127 else None
        ret250 = c / closes_hist[-251] - 1.0 if n_h >= 251 else None
        vaa[sym] = (
            (12.0 * ret21 + 4.0 * ret63 + 2.0 * ret126 + 1.0 * ret250) / 19.0
            if (ret21 is not None and ret63 is not None and ret126 is not None and ret250 is not None)
            else None
        )
        r20[sym] = ret20
        r21[sym] = ret21
        r63[sym] = ret63
        sma50[sym] = c / statistics.fmean(closes_hist[-50:]) - 1.0 if n_h >= 50 else None
        sma100[sym] = c / statistics.fmean(closes_hist[-100:]) - 1.0 if n_h >= 100 else None
        sma200[sym] = c / statistics.fmean(closes_hist[-200:]) - 1.0 if n_h >= 200 else None
        v10[sym] = _compute_log_vol(closes_hist, 10)
        v20[sym] = _compute_log_vol(closes_hist, 20)
        v60[sym] = _compute_log_vol(closes_hist, 60)

    emo_z, attn_sent = _latest_crypto_features(crypto_rows, cutoff_utc)
    shy_vaa = vaa.get("SHY.US") or 0.0
    shy_r20 = r20.get("SHY.US") or 0.0
    shy_r21 = r21.get("SHY.US") or 0.0

    # 1. Tactical Satellite A: IBIT.US (0% .. 12%)
    w_ibit = 0.0
    ibit_meta: dict[str, Any] = {"active": False}
    if "IBIT.US" in active_syms:
        ib_r20 = r20.get("IBIT.US")
        ib_sma50 = sma50.get("IBIT.US")
        ib_v10 = v10.get("IBIT.US")
        ib_v20 = v20.get("IBIT.US")
        ib_v60 = v60.get("IBIT.US")
        price_trend_ok = (
            ib_r20 is not None
            and ib_sma50 is not None
            and ib_v10 is not None
            and ib_v20 is not None
            and ib_v60 is not None
            and ib_r20 > shy_r20
            and ib_sma50 > 0.0
            and ib_v10 < 1.45 * ib_v60
        )
        if price_trend_ok and ib_v20 is not None:
            if attn_sent is not None and emo_z is not None:
                if attn_sent > -0.25 and emo_z < 2.5:
                    sent_mult = min(1.0, max(0.55, 0.75 + 0.25 * attn_sent))
                    w_ibit = min(ibit_cap, (0.045 / max(ib_v20, 0.25)) * sent_mult)
                    ibit_meta = {
                        "active": True,
                        "mode": "cryptoracle_gated",
                        "attn_sent": round(attn_sent, 4),
                        "emo_z": round(emo_z, 4),
                    }
            else:
                w_ibit = min(0.06, 0.025 / max(ib_v20, 0.25))
                ibit_meta = {"active": True, "mode": "pre_2025_price_only"}

    # 2. Tactical Satellite B: China Trend Sleeve (KWEB.US / ASHR.US, 0% .. 8%)
    w_china: dict[str, float] = {}
    best_china: tuple[float, str, float] | None = None
    for c_sym in CHINA_CANDIDATES:
        if c_sym not in active_syms:
            continue
        c_vaa = vaa.get(c_sym)
        c_r21 = r21.get(c_sym)
        c_r63 = r63.get(c_sym)
        c_sma100 = sma100.get(c_sym)
        c_v10 = v10.get(c_sym)
        c_v20 = v20.get(c_sym)
        c_v60 = v60.get(c_sym)
        if (
            c_vaa is not None
            and c_r21 is not None
            and c_r63 is not None
            and c_sma100 is not None
            and c_v10 is not None
            and c_v20 is not None
            and c_v60 is not None
            and (c_vaa - shy_vaa) > 0.0
            and c_r21 > shy_r21
            and c_sma100 > 0.0
            and c_v10 < 1.40 * c_v60
        ):
            score = (0.6 * c_r21 + 0.4 * c_r63) / max(c_v20, 0.15)
            if best_china is None or score > best_china[0]:
                best_china = (score, c_sym, c_v20)
    if best_china is not None and best_china[0] > 0.0:
        _, c_winner, c_vol = best_china
        w_china[c_winner] = min(china_cap, 0.020 / max(c_vol, 0.15))

    # 3. All-Weather Core Risk-Budgeted Sleeves + PAA Breadth / SHY Safe Haven
    core_budget = float(INVESTED_BUDGET) - w_ibit - sum(w_china.values())
    slot_cap = core_budget / len(CORE_SLEEVES)
    raw_core: dict[str, float] = {}
    n_pos_vaa = 0

    for sym in CORE_SLEEVES:
        s_vaa = vaa.get(sym)
        s_sma200 = sma200.get(sym)
        s_v10 = v10.get(sym) or 0.12
        s_v20 = v20.get(sym) or 0.12
        s_v60 = v60.get(sym) or 0.12
        excess_vaa = (s_vaa - shy_vaa) if s_vaa is not None else -1.0
        above_200 = (s_sma200 is not None) and (s_sma200 > 0.0)
        if excess_vaa > 0.0:
            n_pos_vaa += 1

        var_gov = (
            min(1.0, (s_v60 * s_v60) / max(s_v20 * s_v20, 1e-4))
            if (s_v20 > 1.15 * s_v60 or s_v10 > 1.35 * s_v60)
            else 1.0
        )
        inv_vol_tilt = 0.12 / max(min(s_v60, 0.24), 0.08)

        if excess_vaa > 0.0 and above_200:
            mult = min(1.25, 0.95 * inv_vol_tilt * var_gov)
        elif above_200 or excess_vaa > 0.0:
            mult = min(0.85, 0.65 * inv_vol_tilt * var_gov)
        else:
            mult = 0.0

        if sym == "IEF.US" and mult > 0.0 and "TLT.US" in active_syms:
            tlt_vaa = vaa.get("TLT.US")
            tlt_sma200 = sma200.get("TLT.US")
            tlt_v10 = v10.get("TLT.US") or 0.16
            tlt_v60 = v60.get("TLT.US") or 0.16
            if (
                tlt_vaa is not None
                and s_vaa is not None
                and tlt_vaa > s_vaa > shy_vaa
                and (tlt_sma200 or -1.0) > 0.0
                and tlt_v10 <= tlt_v60
            ):
                alloc = slot_cap * mult
                raw_core["IEF.US"] = 0.65 * alloc
                raw_core["TLT.US"] = 0.35 * alloc
                continue

        if mult > 0.0:
            raw_core[sym] = slot_cap * mult

    if n_pos_vaa == 0:
        paa_keep = 0.25
    elif n_pos_vaa == 1:
        paa_keep = 0.65
    else:
        paa_keep = 1.0

    total_core_raw = sum(raw_core.values())
    scale = min(1.0, core_budget / total_core_raw) * paa_keep if total_core_raw > 0 else 0.0
    scaled_core = {sym: w * scale for sym, w in raw_core.items() if w * scale >= 0.01}

    used = w_ibit + sum(w_china.values()) + sum(scaled_core.values())
    defensive_slack = max(0.0, float(INVESTED_BUDGET) - used)

    combined: dict[str, float] = dict(scaled_core)
    if w_ibit >= 0.01:
        combined["IBIT.US"] = w_ibit
    for c_sym, cw in w_china.items():
        if cw >= 0.01:
            combined[c_sym] = cw

    gld_r21 = r21.get("GLD.US") or -1.0
    if defensive_slack > 0.02 and gld_r21 > shy_r21 and gld_r21 > 0.01:
        cur_gld = combined.get("GLD.US", 0.0)
        gld_add = min(0.20 * defensive_slack, max(0.0, 0.30 - cur_gld))
        if gld_add >= 0.005:
            combined["GLD.US"] = cur_gld + gld_add
            defensive_slack -= gld_add

    if defensive_slack >= 0.005 and "SHY.US" in active_syms:
        combined["SHY.US"] = combined.get("SHY.US", 0.0) + defensive_slack

    quantized: dict[str, Decimal] = {}
    for sym in sorted(combined):
        qw = _q_weight(combined[sym])
        if qw > 0:
            quantized[sym] = qw
    total_q = sum(quantized.values(), Decimal(0))
    if total_q > INVESTED_BUDGET:
        excess = total_q - INVESTED_BUDGET
        largest = max(quantized, key=lambda k: quantized[k])
        quantized[largest] = quantized[largest] - excess

    active_set = frozenset(sym for sym, qw in quantized.items() if qw >= Decimal("0.01"))

    retained_drift = False
    if actual_sleeve_weights is not None and prev_active_regime is not None:
        max_drift = max(
            abs(actual_sleeve_weights.get(s, 0.0) - float(quantized.get(s, Decimal(0))))
            for s in active_syms
        )
        if active_set == prev_active_regime and max_drift < drift_band:
            retained_drift = True
            frozen: dict[str, Decimal] = {}
            for s in sorted(actual_sleeve_weights):
                qw = _q_weight(actual_sleeve_weights[s])
                if qw > 0:
                    frozen[s] = qw
            total_f = sum(frozen.values(), Decimal(0))
            if total_f > INVESTED_BUDGET and frozen:
                largest_f = max(frozen, key=lambda k: frozen[k])
                frozen[largest_f] = frozen[largest_f] - (total_f - INVESTED_BUDGET)
            quantized = frozen

    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "n_pos_vaa": n_pos_vaa,
        "paa_keep": paa_keep,
        "ibit": ibit_meta,
        "china": list(w_china.keys()),
        "active_regime": sorted(active_set),
        "retained_via_drift_band": retained_drift,
        "shy_weight": float(quantized.get("SHY.US", Decimal(0))),
    }
    return quantized, diagnostics


# ---------------------------------------------------------------------------
# Track 2 Winner 1: `us_macro_v4_rp_sbc` (Staggered 2W K=2 Tranches)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UsMacroV4Config:
    """Configuration for `us_macro_v4_rp_sbc` (Track 2 Winner 1, Staggered 2W)."""

    # 1. Core Risk Budgets (Growth, Quality-Value, Gold, Duration)
    b_qqq: float = 1.05
    b_schd: float = 1.05
    b_gld: float = 1.15
    b_ief: float = 0.75

    # 2. Continuous Multi-Speed Trend Signal & Conviction Response
    signal_mode: Literal["blend", "tsmom_fast", "ewmac_fast", "vaa_cont"] = "blend"
    response_center: float = -0.25
    response_slope: float = 1.35
    bear_cutoff: float = -0.55
    fast_brake_thresh: float = -0.35
    fast_brake_rate: float = 0.85
    conviction_boost: float = 0.45

    # 3. Risk Parity, Moreira-Muir Downside Variance Scaling & Vol Ceiling
    vol_floor: float = 0.085
    vol_cap: float = 0.28
    use_downside_rp_vol: bool = False
    var_spike_power: float = 1.8
    deploy_breadth_scale: float = 1.65
    target_port_vol: float = 0.110
    max_single_weight: float = 0.34
    asset_vol_cap: float = 0.055

    # 4. Clean Continuous AQR Stock-Bond Correlation Regime + Antonacci Cash Rule
    use_clean_sbc: bool = True
    sbc_bond_penalty: float = 0.75
    sbc_bond_boost: float = 0.45
    def_gld_share: float = 0.25
    def_gld_cap: float = 0.34
    def_ief_share: float = 0.25
    use_tlt_upgrade: bool = True
    tlt_max_share: float = 0.25
    use_shy_rate_hike_cash: bool = True
    shy_cash_r63_thresh: float = -0.002

    # 5. Asymmetric BAA Canary Crash Brake
    use_canary_brake: bool = True
    canary_min_scale: float = 0.55

    # 6. Tactical Satellites
    ibit_cap: float = 0.12
    ibit_vol_budget: float = 0.055
    ibit_behav_thresh: float = 0.0
    china_cap: float = 0.0

    # 7. Rebalancing & Execution Smoothing
    drift_band: float = 0.045
    min_l1_turnover: float = 0.0
    staggered_2w: bool = True

    # 8. Opt-In Semiconductor Core-Split Pillar (D8-safe; disabled by default: b_smh=0.0)
    b_smh: float = 0.0
    semi_symbol: str = "SMH.US"
    semi_vol_cap: float = 1.0
    eq_corr_window: int = 126

    def __post_init__(self) -> None:
        if self.b_smh < 0.0:
            raise ValueError(f"b_smh must be >= 0.0, got {self.b_smh}")
        if self.b_smh > 0.0:
            if not self.semi_symbol:
                raise ValueError("semi_symbol must be non-empty when b_smh > 0")
            if self.semi_symbol in CORE_SLEEVES:
                raise ValueError(
                    f"semi_symbol {self.semi_symbol!r} duplicates a core sleeve in {CORE_SLEEVES}"
                )
            if self.semi_vol_cap < self.vol_floor:
                raise ValueError(
                    f"semi_vol_cap ({self.semi_vol_cap}) must be >= vol_floor ({self.vol_floor})"
                )
        if self.eq_corr_window < 1:
            raise ValueError(f"eq_corr_window must be >= 1, got {self.eq_corr_window}")

    @classmethod
    def with_smh_core_split(cls, semi_symbol: str = "SMH.US") -> UsMacroV4Config:
        """Preset splitting the 1.05 growth risk budget into QQQ (0.65) + semi ETF (0.40)."""
        return cls(b_qqq=0.65, b_smh=0.40, semi_symbol=semi_symbol)


_DEFAULT_V4_CONFIG = UsMacroV4Config()


def _v4_eval_symbols(cfg: UsMacroV4Config) -> tuple[str, ...]:
    """Ordered universe evaluated by `us_macro_v4` (skips dead China ETFs when `china_cap <= 0`)."""
    base = US_MACRO_ETFS if cfg.china_cap > 0.0 else US_MACRO_V4_ACTIVE_ETFS
    if cfg.b_smh > 0.0 and cfg.semi_symbol and cfg.semi_symbol not in base:
        return (*base, cfg.semi_symbol)
    return base


def _parse_utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value))
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _compute_downside_log_vol(closes: Sequence[float], window: int) -> float | None:
    if len(closes) < window + 1:
        return None
    sub = closes[-(window + 1) :]
    neg_sq = [min(0.0, math.log(b / a)) ** 2 for a, b in itertools.pairwise(sub)]
    return math.sqrt(statistics.fmean(neg_sq) * 252.0)


def _ewma_series(values: Sequence[float], span: int) -> list[float]:
    """Strictly causal standard EWMA series (alpha = 2 / (span + 1))."""
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out: list[float] = []
    acc = values[0]
    for v in values:
        acc = alpha * v + (1.0 - alpha) * acc
        out.append(acc)
    return out


def _ewm_vol_series(closes: Sequence[float], span: int) -> list[float | None]:
    """Strictly causal annualized EWMA volatility of daily log returns."""
    out: list[float | None] = [None]
    if len(closes) < 2:
        return out
    alpha = 2.0 / (span + 1.0)
    var_acc: float | None = None
    min_obs = min(15, span)
    for i in range(1, len(closes)):
        lr = math.log(closes[i] / closes[i - 1])
        r2 = lr * lr
        var_acc = r2 if var_acc is None else (alpha * r2 + (1.0 - alpha) * var_acc)
        if i >= min_obs:
            out.append(math.sqrt(max(var_acc, 1e-12) * 252.0))
        else:
            out.append(None)
    return out


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 15 or n != len(ys):
        return None
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    denom = math.sqrt(vx * vy)
    if denom <= 1e-14:
        return 0.0
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    return max(-1.0, min(1.0, cov / denom))


def _clipped_eq_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Strictly causal Pearson correlation clipped to `[0.35, 0.98]`, or `None` if `< 30` obs."""
    if len(xs) < EQ_CORR_MIN_OBS or len(xs) != len(ys):
        return None
    raw = _pearson_corr(xs, ys)
    if raw is None:
        return None
    return max(EQ_CORR_CLIP_LOW, min(EQ_CORR_CLIP_HIGH, raw))


def _quantize_budget_v4(combined: Mapping[str, float]) -> dict[str, Decimal]:
    quantized: dict[str, Decimal] = {}
    for sym in sorted(combined):
        qw = _q_weight(combined[sym])
        if qw > 0:
            quantized[sym] = qw
    total_q = sum(quantized.values(), Decimal(0))
    if total_q > INVESTED_BUDGET and quantized:
        excess = total_q - INVESTED_BUDGET
        largest = max(quantized, key=lambda k: quantized[k])
        quantized[largest] = max(Decimal(0), quantized[largest] - excess)
    return {k: v for k, v in quantized.items() if v > 0}


def _build_crypto_4f_timeline(
    crypto_rows: Sequence[Mapping[str, Any]],
) -> list[tuple[datetime, float, float | None, float | None, float | None]]:
    """Precompute strictly causal `(avail_utc, emo_z, ced_z60, ns_z60, ic_z60)` series."""
    sorted_rows = sorted(crypto_rows, key=lambda r: _parse_utc(r["period_end"]))
    net_sents: list[float] = []
    ceds: list[float] = []
    log_interacts: list[float] = []
    interact_chg5s: list[float] = []
    timeline: list[tuple[datetime, float, float | None, float | None, float | None]] = []

    for r in sorted_rows:
        period_end = _parse_utc(r["period_end"])
        avail_utc = period_end + CRYPTO_PUB_LAG
        emo_z = float(r["emo_z"])
        ns = float(r["net_sentiment"])
        li = math.log1p(float(r["interaction_count"]))
        net_sents.append(ns)
        log_interacts.append(li)
        ns_z60 = _zscore_trailing(net_sents, window=60, min_obs=15)

        ced_raw = r.get("ced")
        if ced_raw is not None:
            ceds.append(float(ced_raw))
            ced_z60 = _zscore_trailing(ceds, window=60, min_obs=15)
        else:
            ced_z60 = None

        if len(log_interacts) >= 6:
            interact_chg5s.append(li - log_interacts[-6])
        ic_z60 = _zscore_trailing(interact_chg5s, window=60, min_obs=15)
        timeline.append((avail_utc, emo_z, ced_z60, ns_z60, ic_z60))

    return timeline


def _latest_crypto_4f(
    timeline: Sequence[tuple[datetime, float, float | None, float | None, float | None]],
    cutoff_utc: datetime,
) -> tuple[float | None, float | None, float | None, float | None]:
    latest: tuple[float | None, float | None, float | None, float | None] = (
        None,
        None,
        None,
        None,
    )
    for avail_utc, emo_z, ced_z60, ns_z60, ic_z60 in timeline:
        if avail_utc <= cutoff_utc:
            latest = (emo_z, ced_z60, ns_z60, ic_z60)
        else:
            break
    return latest


def _wavg(pairs: Sequence[tuple[float | None, float]]) -> float | None:
    num = 0.0
    den = 0.0
    for v, w in pairs:
        if v is not None and math.isfinite(v):
            num += v * w
            den += w
    return (num / den) if den > 1e-9 else None


def _v4_trend_components(
    sym: str,
    scores: Mapping[str, Mapping[str, float | None]],
    cfg: UsMacroV4Config,
) -> tuple[float | None, float | None, float | None]:
    """Strictly causal multi-speed trend z-scores with Antonacci max(0, r_SHY) hurdle."""
    v60 = max(scores["ewm_vol_60"].get(sym) or scores["vol_60d"].get(sym) or 0.12, 0.03)

    def _adj_ts(r_name: str, h: int, fallback_name: str) -> float | None:
        ra = scores[r_name].get(sym)
        rs = scores[r_name].get("SHY.US")
        if ra is None or rs is None:
            return scores[fallback_name].get(sym)
        return (ra - max(0.0, rs)) / (v60 * math.sqrt(h / 252.0))

    ts21 = _adj_ts("ret_21d", 21, "tsmom_21")
    ts63 = _adj_ts("ret_63d", 63, "tsmom_63")
    ts126 = _adj_ts("ret_126d", 126, "tsmom_126")
    ts250 = _adj_ts("ret_250d", 250, "tsmom_250")
    e8 = scores["ewmac_8_32"].get(sym)
    e16 = scores["ewmac_16_64"].get(sym)
    e32 = scores["ewmac_32_128"].get(sym)
    e64 = scores["ewmac_64_256"].get(sym)

    fast_z = _wavg([(ts21, 0.50), (e8, 0.50)])
    slow_z = _wavg([(ts126, 0.35), (ts250, 0.25), (e32, 0.40)])

    mode = cfg.signal_mode
    if mode == "ewmac_fast":
        comp = _wavg([(e8, 0.30), (e16, 0.35), (e32, 0.25), (e64, 0.10)])
    elif mode == "tsmom_fast":
        comp = _wavg([(ts21, 0.40), (ts63, 0.30), (ts126, 0.20), (ts250, 0.10)])
    elif mode == "vaa_cont":
        comp = _wavg([(ts21, 12.0), (ts63, 4.0), (ts126, 2.0), (ts250, 1.0)])
    else:
        z_ew = _wavg([(e8, 0.30), (e16, 0.35), (e32, 0.25), (e64, 0.10)])
        z_ts = _wavg([(ts21, 0.40), (ts63, 0.30), (ts126, 0.20), (ts250, 0.10)])
        comp = _wavg([(z_ew, 0.45), (z_ts, 0.55)])
    return comp, fast_z, slow_z


def _v4_trend_multiplier(
    comp_z: float | None,
    fast_z: float | None,
    slow_z: float | None,
    cfg: UsMacroV4Config,
) -> float:
    """Smooth continuous participation multiplier in [0, 1] with asymmetric crash brake."""
    if comp_z is None or not math.isfinite(comp_z):
        return 0.0
    if comp_z <= cfg.bear_cutoff:
        return 0.0
    raw_sig = 1.0 / (1.0 + math.exp(-cfg.response_slope * (comp_z - cfg.response_center)))
    floor_sig = 1.0 / (
        1.0 + math.exp(-cfg.response_slope * (cfg.bear_cutoff - cfg.response_center))
    )
    mult = max(0.0, min(1.0, (raw_sig - floor_sig) / max(1.0 - floor_sig, 1e-6)))
    if fast_z is not None and fast_z < cfg.fast_brake_thresh:
        mult *= math.exp(cfg.fast_brake_rate * (fast_z - cfg.fast_brake_thresh))
        if slow_z is not None and slow_z < -0.25 and fast_z < -0.75:
            return 0.0
    return max(0.0, min(1.0, mult))


def _v4_sbc_corr(scores: Mapping[str, Mapping[str, float | None]]) -> float:
    c63 = scores["sbc_corr_63"].get("SPY.US")
    c126 = scores["sbc_corr_126"].get("SPY.US")
    if c63 is not None and c126 is not None:
        return 0.55 * c63 + 0.45 * c126
    return c63 if c63 is not None else (c126 if c126 is not None else 0.0)


def _v4_canary_brake(
    scores: Mapping[str, Mapping[str, float | None]],
    sbc_corr: float,
    cfg: UsMacroV4Config,
) -> float:
    if not cfg.use_canary_brake:
        return 1.0
    ts21 = scores["tsmom_21"]
    ts63 = scores["tsmom_63"]
    e8 = scores["ewmac_8_32"]

    def _fast(sym: str) -> float:
        vals = [x for x in (ts21.get(sym), ts63.get(sym), e8.get(sym)) if x is not None]
        return sum(vals) / len(vals) if vals else 0.0

    eq_fast = 0.5 * (_fast("SPY.US") + _fast("QQQ.US"))
    ief_fast = _fast("IEF.US")
    if eq_fast >= -0.25:
        return 1.0
    sev = min(1.0, (-0.25 - eq_fast) / 1.40)
    if ief_fast < -0.20 and sbc_corr > 0.05:
        sev = min(1.0, sev * 1.35)
    return 1.0 - (1.0 - cfg.canary_min_scale) * sev


def _v4_compute_ibit(
    active_syms: frozenset[str],
    scores: Mapping[str, Mapping[str, float | None]],
    crypto_4f: tuple[float | None, float | None, float | None, float | None],
    cfg: UsMacroV4Config,
) -> tuple[float, dict[str, Any]]:
    if cfg.ibit_cap <= 0.0 or "IBIT.US" not in active_syms:
        return 0.0, {"active": False}
    r20 = scores["ret_20d"]
    shy_r20 = max(0.0, r20.get("SHY.US") or 0.0)
    ib_r20 = r20.get("IBIT.US")
    ib_sma50 = scores["sma_50_gap"].get("IBIT.US")
    ib_v10 = scores["vol_10d"].get("IBIT.US")
    ib_v20 = scores["vol_20d"].get("IBIT.US")
    ib_v60 = scores["vol_60d"].get("IBIT.US")
    if (
        ib_r20 is None
        or ib_sma50 is None
        or ib_v10 is None
        or ib_v20 is None
        or ib_v60 is None
        or ib_r20 <= shy_r20
        or ib_sma50 <= 0.0
        or ib_v10 >= 1.45 * ib_v60
    ):
        return 0.0, {"active": False}

    vol_est = max(ib_v20, 0.25)
    emo_z, ced_z, ns_z, ic_z = crypto_4f
    if emo_z is not None:
        parts: list[tuple[float, float]] = [(emo_z, 0.40)]
        if ced_z is not None:
            parts.append((ced_z, 0.35))
        if ns_z is not None:
            parts.append((ns_z, 0.15))
        if ic_z is not None:
            parts.append((ic_z, 0.10))
        behav_z = sum(v * w for v, w in parts) / sum(w for _, w in parts)
        if behav_z <= cfg.ibit_behav_thresh or emo_z >= 2.30:
            return 0.0, {"active": False, "gated_behav_z": round(behav_z, 3)}
        sent_mult = min(1.15, max(0.45, 0.65 + 0.50 * math.tanh(0.8 * behav_z)))
        w = min(cfg.ibit_cap, (cfg.ibit_vol_budget / vol_est) * sent_mult)
        return w, {"active": True, "mode": "cryptoracle_4f", "behav_z": round(behav_z, 3)}

    w = min(0.06, 0.032 / vol_est)
    return w, {"active": True, "mode": "pre_2025"}


def _v4_compute_china(
    active_syms: frozenset[str],
    scores: Mapping[str, Mapping[str, float | None]],
    cfg: UsMacroV4Config,
) -> dict[str, float]:
    if cfg.china_cap <= 0.0:
        return {}
    ts21 = scores["tsmom_21"]
    ts63 = scores["tsmom_63"]
    r21 = scores["ret_21d"]
    sma100 = scores["sma_100_gap"]
    v10 = scores["vol_10d"]
    v20 = scores["vol_20d"]
    v60 = scores["vol_60d"]
    shy_r21 = max(0.0, r21.get("SHY.US") or 0.0)
    best: tuple[float, str, float] | None = None
    for sym in CHINA_CANDIDATES:
        if sym not in active_syms:
            continue
        z21, z63, c_r21 = ts21.get(sym), ts63.get(sym), r21.get(sym)
        c_sma100, c_v10, c_v20, c_v60 = (
            sma100.get(sym),
            v10.get(sym),
            v20.get(sym),
            v60.get(sym),
        )
        if (
            z21 is not None
            and z63 is not None
            and c_r21 is not None
            and c_sma100 is not None
            and c_v10 is not None
            and c_v20 is not None
            and c_v60 is not None
            and z21 > 0.35
            and z63 > 0.35
            and c_r21 > shy_r21
            and c_sma100 > 0.0
            and c_v10 < 1.35 * c_v60
        ):
            sc = 0.5 * z21 + 0.5 * z63
            if best is None or sc > best[0]:
                best = (sc, sym, max(c_v20, c_v60))
    if best is not None:
        w = min(cfg.china_cap, 0.020 / max(best[2], 0.15))
        if w >= 0.01:
            return {best[1]: w}
    return {}


def _compute_v4_raw_targets_from_scores(
    active_syms: frozenset[str],
    scores: Mapping[str, Mapping[str, float | None]],
    crypto_4f: tuple[float | None, float | None, float | None, float | None],
    cfg: UsMacroV4Config,
) -> tuple[dict[str, float], dict[str, Any]]:
    ewm_v20 = scores["ewm_vol_20"]
    ewm_v60 = scores["ewm_vol_60"]
    v10 = scores["vol_10d"]
    v20 = scores["vol_20d"]
    v60 = scores["vol_60d"]
    dv20 = scores["downside_vol_20"]
    dv60 = scores["downside_vol_60"]

    sbc_corr = _v4_sbc_corr(scores) if cfg.use_clean_sbc else 0.0
    canary_brake = _v4_canary_brake(scores, sbc_corr, cfg)

    # 1. Tactical satellites
    w_ibit, ibit_meta = _v4_compute_ibit(active_syms, scores, crypto_4f, cfg)
    w_china = _v4_compute_china(active_syms, scores, cfg)
    w_ibit *= canary_brake
    if w_ibit < 0.01:
        w_ibit = 0.0
    w_china = {k: v * canary_brake for k, v in w_china.items() if v * canary_brake >= 0.01}
    core_budget = float(INVESTED_BUDGET) - w_ibit - sum(w_china.values())

    # 2. Core 4/5-Pillar Risk Parity + Continuous Trend & Conviction Tilt + Clean AQR SBC
    semi_sym = cfg.semi_symbol
    semi_enabled = cfg.b_smh > 0.0 and bool(semi_sym)
    semi_active = semi_enabled and semi_sym in active_syms
    core_specs: tuple[tuple[str, float], ...]
    if semi_enabled:
        core_specs = (
            ("QQQ.US", cfg.b_qqq),
            (semi_sym, cfg.b_smh),
            ("SCHD.US", cfg.b_schd),
            ("GLD.US", cfg.b_gld),
            ("IEF.US", cfg.b_ief),
        )
    else:
        core_specs = (
            ("QQQ.US", cfg.b_qqq),
            ("SCHD.US", cfg.b_schd),
            ("GLD.US", cfg.b_gld),
            ("IEF.US", cfg.b_ief),
        )
    raw_u: dict[str, float] = {}
    vols_used: dict[str, float] = {}
    tot_b = 0.0
    w_mult_sum = 0.0
    zs: dict[str, float] = {}

    for sym, b_base in core_specs:
        if sym not in active_syms:
            continue
        comp_z, fast_z, slow_z = _v4_trend_components(sym, scores, cfg)
        m_i = _v4_trend_multiplier(comp_z, fast_z, slow_z, cfg)

        sig60 = ewm_v60.get(sym) or v60.get(sym) or 0.14
        sig20 = ewm_v20.get(sym) or v20.get(sym) or sig60
        sig10 = v10.get(sym) or sig20
        d20 = dv20.get(sym)
        d60 = dv60.get(sym)

        if cfg.use_downside_rp_vol and d60 is not None:
            rp_vol = 0.65 * sig60 + 0.35 * (d60 * math.sqrt(2.0))
        else:
            rp_vol = sig60
        eff_vol_cap = cfg.semi_vol_cap if (semi_enabled and sym == semi_sym) else cfg.vol_cap
        sig_eff = max(cfg.vol_floor, min(eff_vol_cap, rp_vol))
        vols_used[sym] = sig60

        ratio_dv = (
            (d20 / max(d60, 0.03))
            if (d20 is not None and d60 is not None and d20 > 1.10 * d60)
            else 1.0
        )
        ratio_v = (
            (max(sig10, sig20) / max(sig60, 0.03))
            if (sig10 > 1.35 * sig60 or sig20 > 1.20 * sig60)
            else 1.0
        )
        spike_ratio = max(ratio_dv, ratio_v)
        var_gov = (1.0 / spike_ratio) ** cfg.var_spike_power if spike_ratio > 1.0 else 1.0

        b_i = b_base
        if sym == "IEF.US" and cfg.use_clean_sbc:
            if sbc_corr > 0.0:
                b_i *= max(0.35, 1.0 - cfg.sbc_bond_penalty * sbc_corr)
            else:
                b_i *= min(1.30, 1.0 - cfg.sbc_bond_boost * sbc_corr)

        tot_b += b_i
        w_mult_sum += b_i * m_i * min(1.0, var_gov)
        zs[sym] = round(comp_z, 3) if comp_z is not None else 0.0

        if m_i > 0.0:
            conv = 1.0 + cfg.conviction_boost * math.tanh(max(0.0, comp_z or 0.0))
            raw_u[sym] = (b_i * m_i * conv * var_gov) / sig_eff

    avg_breadth = (w_mult_sum / tot_b) if tot_b > 1e-9 else 0.0

    # Causal rolling equity correlation for optional semi pillar vs QQQ / SCHD (D8 fix)
    eq_corr_scores = scores.get("eq_corr_126", {})
    rho_semi_qqq_raw = eq_corr_scores.get("QQQ.US") if semi_active else None
    rho_semi_schd_raw = eq_corr_scores.get("SCHD.US") if semi_active else None
    rho_semi_qqq = (
        max(EQ_CORR_CLIP_LOW, min(EQ_CORR_CLIP_HIGH, rho_semi_qqq_raw))
        if rho_semi_qqq_raw is not None
        else EQ_CORR_FALLBACK_QQQ
    )
    rho_semi_schd = (
        max(EQ_CORR_CLIP_LOW, min(EQ_CORR_CLIP_HIGH, rho_semi_schd_raw))
        if rho_semi_schd_raw is not None
        else EQ_CORR_FALLBACK_SCHD
    )

    # Normalize Risk-Parity weights with conservative ex-ante vol ceiling (rho >= 0)
    core_w: dict[str, float] = {}
    unit_vol: float | None = None
    vol_deploy = 0.0
    sum_u = sum(raw_u.values())
    if sum_u > 1e-9:
        norm_w = {sym: u / sum_u for sym, u in raw_u.items()}
        var_est = 0.0
        eq_set = {"QQQ.US", "SCHD.US"}
        if semi_active:
            eq_set.add(semi_sym)
        for s1, w1 in norm_w.items():
            v1 = vols_used[s1]
            for s2, w2 in norm_w.items():
                v2 = vols_used[s2]
                if s1 == s2:
                    rho = 1.0
                elif semi_active and {s1, s2} == {semi_sym, "QQQ.US"}:
                    rho = rho_semi_qqq
                elif semi_active and {s1, s2} == {semi_sym, "SCHD.US"}:
                    rho = rho_semi_schd
                elif s1 in eq_set and s2 in eq_set:
                    rho = 0.70
                elif (s1 in eq_set and s2 == "IEF.US") or (s2 in eq_set and s1 == "IEF.US"):
                    rho = max(0.0, min(0.55, sbc_corr)) if cfg.use_clean_sbc else 0.0
                else:
                    rho = 0.15
                var_est += w1 * w2 * v1 * v2 * rho
        unit_vol = math.sqrt(max(var_est, 1e-6))

        breadth_deploy = min(1.0, cfg.deploy_breadth_scale * avg_breadth)
        vol_deploy = min(1.0, cfg.target_port_vol / unit_vol)
        deploy_frac = min(breadth_deploy, vol_deploy) * canary_brake
        target_core_sum = core_budget * max(0.0, min(1.0, deploy_frac))

        # Iterative water-filling under per-asset weight & vol-contribution cap (up to 5 core pillars)
        rem_budget = target_core_sum
        active_u = dict(raw_u)
        for _ in range(5):
            su = sum(active_u.values())
            if su <= 1e-9 or rem_budget <= 1e-6:
                break
            capped_any = False
            for sym in list(active_u):
                sym_cap = min(
                    cfg.max_single_weight,
                    cfg.asset_vol_cap / max(vols_used[sym], 0.04),
                )
                prop = rem_budget * (active_u[sym] / su)
                if prop > sym_cap:
                    core_w[sym] = sym_cap
                    rem_budget -= sym_cap
                    del active_u[sym]
                    capped_any = True
            if not capped_any:
                for sym, u in active_u.items():
                    core_w[sym] = rem_budget * (u / su)
                break

    # Modest duration upgrade: split IEF with TLT only in negative SBC & calm falling yields
    if (
        cfg.use_tlt_upgrade
        and "IEF.US" in core_w
        and core_w["IEF.US"] >= 0.03
        and "TLT.US" in active_syms
        and sbc_corr <= 0.0
    ):
        z_ief, _, _ = _v4_trend_components("IEF.US", scores, cfg)
        z_tlt, _, _ = _v4_trend_components("TLT.US", scores, cfg)
        tlt_v10 = v10.get("TLT.US") or 0.16
        tlt_v60 = v60.get("TLT.US") or 0.16
        if (
            z_ief is not None
            and z_tlt is not None
            and z_tlt > z_ief > 0.25
            and tlt_v10 <= 1.05 * tlt_v60
        ):
            tlt_share = cfg.tlt_max_share * math.tanh(1.2 * (z_tlt - z_ief))
            if tlt_share >= 0.08:
                alloc = core_w["IEF.US"]
                core_w["IEF.US"] = alloc * (1.0 - tlt_share)
                core_w["TLT.US"] = alloc * tlt_share

    core_w = {k: v for k, v in core_w.items() if v >= 0.01}

    # 3. Clean Regime-Aware Defensive Overflow Router
    combined: dict[str, float] = dict(core_w)
    if w_ibit >= 0.01:
        combined["IBIT.US"] = w_ibit
    for k, v in w_china.items():
        if v >= 0.01:
            combined[k] = v

    defensive_slack = max(0.0, float(INVESTED_BUDGET) - sum(combined.values()))
    if defensive_slack > 0.02:
        if cfg.use_clean_sbc and sbc_corr < -0.05 and "IEF.US" in active_syms:
            z_ief, f_ief, _ = _v4_trend_components("IEF.US", scores, cfg)
            if z_ief is not None and z_ief > 0.20 and (f_ief is None or f_ief > 0.0):
                cur_ief = combined.get("IEF.US", 0.0)
                ief_add = min(
                    cfg.def_ief_share * defensive_slack * math.tanh(0.8 * z_ief),
                    max(0.0, 0.38 - cur_ief),
                    defensive_slack,
                )
                if ief_add >= 0.01:
                    combined["IEF.US"] = cur_ief + ief_add
                    defensive_slack -= ief_add

        if defensive_slack > 0.02 and "GLD.US" in active_syms:
            z_gld, f_gld, _ = _v4_trend_components("GLD.US", scores, cfg)
            r21_gld = scores["ret_21d"].get("GLD.US") or -1.0
            r21_shy = max(0.0, scores["ret_21d"].get("SHY.US") or 0.0)
            if (
                z_gld is not None
                and z_gld > 0.25
                and (f_gld is None or f_gld > 0.0)
                and r21_gld > r21_shy
            ):
                cur_gld = combined.get("GLD.US", 0.0)
                gld_add = min(
                    cfg.def_gld_share * defensive_slack * math.tanh(0.8 * z_gld),
                    max(0.0, cfg.def_gld_cap - cur_gld),
                    defensive_slack,
                )
                if gld_add >= 0.01:
                    combined["GLD.US"] = cur_gld + gld_add
                    defensive_slack -= gld_add

    # Antonacci Cash Rule: park remaining defensive slack in SHY unless SHY trends down
    shy_r63 = scores["ret_63d"].get("SHY.US")
    shy_r21 = scores["ret_21d"].get("SHY.US")
    shy_in_rate_shock = (
        cfg.use_shy_rate_hike_cash
        and shy_r63 is not None
        and shy_r21 is not None
        and shy_r63 < cfg.shy_cash_r63_thresh
        and shy_r21 < 0.0
    )
    if defensive_slack >= 0.005 and "SHY.US" in active_syms and not shy_in_rate_shock:
        combined["SHY.US"] = combined.get("SHY.US", 0.0) + defensive_slack

    eq_corr_diag: dict[str, Any] = (
        {
            "semi_symbol": semi_sym,
            "window": cfg.eq_corr_window,
            "QQQ.US": round(rho_semi_qqq, 4),
            "SCHD.US": round(rho_semi_schd, 4),
            "qqq_fallback": rho_semi_qqq_raw is None,
            "schd_fallback": rho_semi_schd_raw is None,
        }
        if semi_active
        else {}
    )
    meta: dict[str, Any] = {
        "avg_breadth": round(avg_breadth, 4),
        "canary_brake": round(canary_brake, 4),
        "sbc_corr": round(sbc_corr, 4),
        "eq_corr_126": eq_corr_diag,
        "unit_vol": round(unit_vol, 6) if unit_vol is not None else None,
        "vol_deploy": round(vol_deploy, 6),
        "shy_cash_mode": shy_in_rate_shock,
        "zs": zs,
        "ibit": ibit_meta,
    }
    return combined, meta


def _extract_v4_scores_at_date(
    asof_date: date,
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    cfg: UsMacroV4Config | None = None,
) -> tuple[frozenset[str], dict[str, dict[str, float | None]]]:
    """Compute strictly causal v4 feature maps for active v4 ETFs at `asof_date`."""
    eff_cfg = cfg or _DEFAULT_V4_CONFIG
    eval_syms = _v4_eval_symbols(eff_cfg)
    semi_sym = eff_cfg.semi_symbol
    semi_enabled = eff_cfg.b_smh > 0.0 and bool(semi_sym)
    corr_syms = {"SPY.US", "IEF.US"}
    if semi_enabled:
        corr_syms.update((semi_sym, *EQ_CORR_PEERS))

    shy_bars = [b for b in eod_by_symbol.get("SHY.US", ()) if b.session <= asof_date]
    if not shy_bars or shy_bars[-1].session != asof_date:
        raise ValueError(f"SHY.US lacks EOD bar on {asof_date}")

    shy_closes = [b.adj_close for b in shy_bars]
    n_shy = len(shy_closes)
    shy_rets: dict[int, float | None] = {
        h: (shy_closes[-1] / shy_closes[-(h + 1)] - 1.0 if n_shy >= h + 1 else None)
        for h in (21, 63, 126, 250)
    }

    feat_names = (
        "ret_20d",
        "ret_21d",
        "ret_63d",
        "ret_126d",
        "ret_250d",
        "sma_50_gap",
        "sma_100_gap",
        "vol_10d",
        "vol_20d",
        "vol_60d",
        "ewm_vol_20",
        "ewm_vol_60",
        "downside_vol_20",
        "downside_vol_60",
        "tsmom_21",
        "tsmom_63",
        "tsmom_126",
        "tsmom_250",
        "ewmac_8_32",
        "ewmac_16_64",
        "ewmac_32_128",
        "ewmac_64_256",
        "sbc_corr_63",
        "sbc_corr_126",
        "eq_corr_126",
    )
    scores: dict[str, dict[str, float | None]] = {name: {} for name in feat_names}
    active_syms: set[str] = set()
    lr_by_sym: dict[str, dict[date, float]] = {}

    for sym in eval_syms:
        bars = [b for b in eod_by_symbol.get(sym, ()) if b.session <= asof_date]
        if not bars or bars[-1].session != asof_date:
            continue
        active_syms.add(sym)
        closes = [b.adj_close for b in bars]
        c = closes[-1]
        n_h = len(closes)

        if sym in corr_syms:
            lr_by_sym[sym] = {
                bars[i].session: math.log(bars[i].adj_close / bars[i - 1].adj_close)
                for i in range(1, n_h)
            }

        r20 = c / closes[-21] - 1.0 if n_h >= 21 else None
        r21 = c / closes[-22] - 1.0 if n_h >= 22 else None
        r63 = c / closes[-64] - 1.0 if n_h >= 64 else None
        r126 = c / closes[-127] - 1.0 if n_h >= 127 else None
        r250 = c / closes[-251] - 1.0 if n_h >= 251 else None
        sma50 = c / statistics.fmean(closes[-50:]) - 1.0 if n_h >= 50 else None
        sma100 = c / statistics.fmean(closes[-100:]) - 1.0 if n_h >= 100 else None
        v10 = _compute_log_vol(closes, 10)
        v20 = _compute_log_vol(closes, 20)
        v60 = _compute_log_vol(closes, 60)
        dv20 = _compute_downside_log_vol(closes, 20)
        dv60 = _compute_downside_log_vol(closes, 60)
        ewm_v20 = _ewm_vol_series(closes, 20)[-1]
        ewm_v60 = _ewm_vol_series(closes, 60)[-1]

        vol_scale = max(ewm_v60 or v60 or v20 or 0.12, 0.03)

        def _tsmom(ret_val: float | None, h: int, v_scale: float = vol_scale) -> float | None:
            shy_r = shy_rets[h]
            if ret_val is None or shy_r is None:
                return None
            return (ret_val - shy_r) / (v_scale * math.sqrt(h / 252.0))

        ema_8 = _ewma_series(closes, 8)[-1]
        ema_16 = _ewma_series(closes, 16)[-1]
        ema_32 = _ewma_series(closes, 32)[-1]
        ema_64 = _ewma_series(closes, 64)[-1]
        ema_128 = _ewma_series(closes, 128)[-1]
        ema_256 = _ewma_series(closes, 256)[-1]
        daily_vol = vol_scale / math.sqrt(252.0)

        def _ewmac(
            fast_v: float,
            slow_v: float,
            min_bars: int,
            slow_span: int,
            hist_len: int = n_h,
            close_px: float = c,
            d_vol: float = daily_vol,
        ) -> float | None:
            if hist_len < min_bars or close_px <= 0.0:
                return None
            return (fast_v - slow_v) / (close_px * d_vol * math.sqrt(slow_span / 4.0))

        scores["ret_20d"][sym] = r20
        scores["ret_21d"][sym] = r21
        scores["ret_63d"][sym] = r63
        scores["ret_126d"][sym] = r126
        scores["ret_250d"][sym] = r250
        scores["sma_50_gap"][sym] = sma50
        scores["sma_100_gap"][sym] = sma100
        scores["vol_10d"][sym] = v10
        scores["vol_20d"][sym] = v20
        scores["vol_60d"][sym] = v60
        scores["ewm_vol_20"][sym] = ewm_v20
        scores["ewm_vol_60"][sym] = ewm_v60
        scores["downside_vol_20"][sym] = dv20
        scores["downside_vol_60"][sym] = dv60
        scores["tsmom_21"][sym] = _tsmom(r21, 21)
        scores["tsmom_63"][sym] = _tsmom(r63, 63)
        scores["tsmom_126"][sym] = _tsmom(r126, 126)
        scores["tsmom_250"][sym] = _tsmom(r250, 250)
        scores["ewmac_8_32"][sym] = _ewmac(ema_8, ema_32, 32, 32)
        scores["ewmac_16_64"][sym] = _ewmac(ema_16, ema_64, 64, 64)
        scores["ewmac_32_128"][sym] = _ewmac(ema_32, ema_128, 128, 128)
        scores["ewmac_64_256"][sym] = _ewmac(ema_64, ema_256, 200, 256)

    # Causal 63d/126d stock-bond correlation corr(SPY, IEF)
    lr_spy = lr_by_sym.get("SPY.US", {})
    lr_ief = lr_by_sym.get("IEF.US", {})
    common_dates = sorted(d for d in lr_spy if d in lr_ief)
    if common_dates:
        spy_lrs = [lr_spy[d] for d in common_dates]
        ief_lrs = [lr_ief[d] for d in common_dates]
        scores["sbc_corr_63"]["SPY.US"] = (
            _pearson_corr(spy_lrs[-63:], ief_lrs[-63:])
            if len(spy_lrs) >= 63
            else _pearson_corr(spy_lrs, ief_lrs)
        )
        scores["sbc_corr_126"]["SPY.US"] = (
            _pearson_corr(spy_lrs[-126:], ief_lrs[-126:])
            if len(spy_lrs) >= 126
            else _pearson_corr(spy_lrs, ief_lrs)
        )

    # Causal rolling eq_corr_window Pearson correlation for optional semi pillar vs QQQ / SCHD
    if semi_enabled and semi_sym in lr_by_sym:
        lr_semi = lr_by_sym[semi_sym]
        eq_win = eff_cfg.eq_corr_window
        for peer in EQ_CORR_PEERS:
            lr_peer = lr_by_sym.get(peer)
            if not lr_peer:
                continue
            common_eq = sorted(d for d in lr_semi if d in lr_peer)
            if len(common_eq) >= EQ_CORR_MIN_OBS:
                sub_d = common_eq[-eq_win:]
                corr_val = _clipped_eq_corr(
                    [lr_semi[d] for d in sub_d],
                    [lr_peer[d] for d in sub_d],
                )
                if corr_val is not None:
                    scores["eq_corr_126"][peer] = corr_val

    return frozenset(active_syms), scores


def _apply_staggered_2w_tranches(
    fresh_raw: Mapping[str, float],
    tranche_state: Mapping[str, Any] | None,
    *,
    staggered_2w: bool,
) -> tuple[dict[str, float], dict[str, Any] | None, bool, int | None]:
    """Update K=2 staggered 2W tranches and return `(blended_raw, next_state, cold_start, slot)`."""
    if not staggered_2w:
        return dict(fresh_raw), None, False, None

    raw_tranches = tranche_state.get("tranches") if tranche_state is not None else None
    valid_existing = (
        isinstance(raw_tranches, Sequence)
        and not isinstance(raw_tranches, (str, bytes))
        and len(raw_tranches) == 2
        and isinstance(raw_tranches[0], Mapping)
        and isinstance(raw_tranches[1], Mapping)
    )
    if not valid_existing or tranche_state is None:
        slot0 = dict(fresh_raw)
        slot1 = dict(fresh_raw)
        next_state: dict[str, Any] = {
            "tranches": [slot0, slot1],
            "step": 1,
        }
        return dict(fresh_raw), next_state, True, 0

    assert raw_tranches is not None
    step = int(tranche_state.get("step", 0))
    slot0 = {str(k): float(v) for k, v in raw_tranches[0].items()}
    slot1 = {str(k): float(v) for k, v in raw_tranches[1].items()}
    slot = step % 2
    if slot == 0:
        slot0 = dict(fresh_raw)
    else:
        slot1 = dict(fresh_raw)
    all_k = set(slot0) | set(slot1)
    blended = {k: 0.5 * slot0.get(k, 0.0) + 0.5 * slot1.get(k, 0.0) for k in all_k}
    next_state = {
        "tranches": [slot0, slot1],
        "step": step + 1,
    }
    return blended, next_state, False, slot


def compute_us_macro_v4_targets(
    asof_date: date,
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    crypto_rows: Sequence[Mapping[str, Any]],
    *,
    tranche_state: Mapping[str, Any] | None = None,
    actual_sleeve_weights: Mapping[str, float] | None = None,
    prev_active_regime: frozenset[str] | None = None,
    config: UsMacroV4Config | None = None,
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    """Compute Track 2 W1 `us_macro_v4_rp_sbc` (Staggered 2W K=2) sleeve weights at `asof_date`."""
    cfg = config or _DEFAULT_V4_CONFIG
    active_syms, scores = _extract_v4_scores_at_date(asof_date, eod_by_symbol, cfg=cfg)
    crypto_timeline = _build_crypto_4f_timeline(crypto_rows)
    if crypto_timeline and asof_date >= crypto_timeline[0][0].date() - timedelta(days=1):
        _, cutoff_utc = us_close_and_cutoff(asof_date)
        crypto_4f = _latest_crypto_4f(crypto_timeline, cutoff_utc)
    else:
        crypto_4f = (None, None, None, None)

    fresh_raw, meta = _compute_v4_raw_targets_from_scores(active_syms, scores, crypto_4f, cfg)
    blended_raw, next_tranche_state, cold_start, updated_slot = _apply_staggered_2w_tranches(
        fresh_raw, tranche_state, staggered_2w=cfg.staggered_2w
    )
    quantized = _quantize_budget_v4(blended_raw)

    active_set = frozenset(sym for sym, qw in quantized.items() if qw >= Decimal("0.01"))
    core_active = frozenset(sym for sym, qw in quantized.items() if qw >= Decimal("0.04"))
    next_regime_set = core_active if cfg.min_l1_turnover > 0.0 else active_set

    retained_drift = False
    max_drift = 0.0
    l1_turnover = 0.0
    regime_changed = True

    if actual_sleeve_weights is not None and prev_active_regime is not None:
        diffs = [
            abs(actual_sleeve_weights.get(s, 0.0) - float(quantized.get(s, Decimal(0))))
            for s in active_syms
        ]
        max_drift = max(diffs) if diffs else 0.0
        l1_turnover = 0.5 * sum(diffs)
        if cfg.min_l1_turnover > 0.0:
            regime_changed = core_active != prev_active_regime
            should_submit = (
                (l1_turnover >= cfg.min_l1_turnover)
                or (max_drift >= cfg.drift_band)
                or (regime_changed and l1_turnover >= 0.5 * cfg.min_l1_turnover)
            )
        else:
            regime_changed = active_set != prev_active_regime
            should_submit = regime_changed or (max_drift >= cfg.drift_band)

        if not should_submit:
            retained_drift = True
            next_regime_set = prev_active_regime
            frozen: dict[str, Decimal] = {}
            for s in sorted(actual_sleeve_weights):
                qw = _q_weight(actual_sleeve_weights[s])
                if qw > 0:
                    frozen[s] = qw
            total_f = sum(frozen.values(), Decimal(0))
            if total_f > INVESTED_BUDGET and frozen:
                largest_f = max(frozen, key=lambda k: frozen[k])
                frozen[largest_f] = max(Decimal(0), frozen[largest_f] - (total_f - INVESTED_BUDGET))
            quantized = {k: v for k, v in frozen.items() if v > 0}

    non_shy_sum = sum(float(w) for s, w in quantized.items() if s != "SHY.US")
    diagnostics: dict[str, Any] = {
        "session": asof_date.isoformat(),
        "strategy": "us_macro_v4_rp_sbc",
        "staggered_2w": cfg.staggered_2w,
        "tranche_cold_start": cold_start,
        "tranche_updated_slot": updated_slot,
        "tranche_state": next_tranche_state,
        "fresh_targets": {k: round(v, 8) for k, v in sorted(fresh_raw.items())},
        "avg_breadth": meta["avg_breadth"],
        "canary_brake": meta["canary_brake"],
        "sbc_corr": meta["sbc_corr"],
        "eq_corr_126": meta["eq_corr_126"],
        "unit_vol": meta["unit_vol"],
        "vol_deploy": meta["vol_deploy"],
        "shy_cash_mode": meta["shy_cash_mode"],
        "zs": meta["zs"],
        "ibit": meta["ibit"],
        "active_regime": sorted(next_regime_set),
        "max_drift": round(max_drift, 5),
        "l1_turnover": round(l1_turnover, 5),
        "regime_changed": regime_changed,
        "retained_via_drift_band": retained_drift,
        "shy_weight": float(quantized.get("SHY.US", Decimal(0))),
        "defensive_slack": round(min(1.0, max(0.0, 1.0 - non_shy_sum)), 6),
    }
    return quantized, diagnostics


def compute_us_macro_v4_daily_curve(
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
    crypto_rows: Sequence[Mapping[str, Any]],
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    config: UsMacroV4Config | None = None,
    oneway_cost_bps: float = 1.0,
    include_weight_history: bool = False,
) -> dict[str, Any]:
    """Reconstruct causal daily NAV and defensive slack for `us_macro_v4_rp_sbc` (T+1 open fills).

    Precomputes causal EWM/correlation/Cryptoracle series in a single pass so `portfolio_alloc.py`
    can bootstrap historical sleeve returns and defensive slack without TradeMaster dependencies.
    """
    cfg = config or _DEFAULT_V4_CONFIG
    eval_syms = _v4_eval_symbols(cfg)
    semi_sym = cfg.semi_symbol
    semi_enabled = cfg.b_smh > 0.0 and bool(semi_sym)
    corr_syms = {"SPY.US", "IEF.US"}
    if semi_enabled:
        corr_syms.update((semi_sym, *EQ_CORR_PEERS))

    shy_all = sorted(eod_by_symbol.get("SHY.US", ()), key=lambda b: b.session)
    if not shy_all:
        raise ValueError("SHY.US bars are required to compute us_macro_v4 daily curve")

    eff_end = end_date if end_date is not None else shy_all[-1].session
    if start_date is not None:
        eff_start = start_date
    else:
        default_2024 = next((b.session for b in shy_all if b.session >= date(2024, 1, 2)), None)
        eff_start = default_2024 if default_2024 is not None else shy_all[0].session

    sessions = [b.session for b in shy_all if eff_start <= b.session <= eff_end]
    if not sessions:
        raise ValueError(f"No SHY.US sessions in [{eff_start}, {eff_end}]")

    next_sess = next_market_session("US", sessions[-1])
    week_ends = week_end_sessions(sessions, next_sess)

    # Precompute per-symbol sorted bars & causal EWMA/EWM-vol series once
    bars_by_sym: dict[str, list[UsBarRecord]] = {}
    bar_idx_by_sym: dict[str, dict[date, int]] = {}
    closes_by_sym: dict[str, list[float]] = {}
    ewm_v20_by_sym: dict[str, list[float | None]] = {}
    ewm_v60_by_sym: dict[str, list[float | None]] = {}
    emas_by_sym: dict[str, dict[int, list[float]]] = {}
    lr_by_sym: dict[str, dict[date, float]] = {}

    for sym in eval_syms:
        s_bars = sorted(
            (b for b in eod_by_symbol.get(sym, ()) if b.session <= eff_end),
            key=lambda b: b.session,
        )
        if not s_bars:
            continue
        bars_by_sym[sym] = s_bars
        bar_idx_by_sym[sym] = {b.session: i for i, b in enumerate(s_bars)}
        cs = [b.adj_close for b in s_bars]
        closes_by_sym[sym] = cs
        ewm_v20_by_sym[sym] = _ewm_vol_series(cs, 20)
        ewm_v60_by_sym[sym] = _ewm_vol_series(cs, 60)
        emas_by_sym[sym] = {span: _ewma_series(cs, span) for span in (8, 16, 32, 64, 128, 256)}
        if sym in corr_syms:
            lr_by_sym[sym] = {
                s_bars[i].session: math.log(cs[i] / cs[i - 1]) for i in range(1, len(s_bars))
            }

    # Precompute causal rolling SBC correlation on SPY/IEF aligned return dates
    lr_spy = lr_by_sym.get("SPY.US", {})
    lr_ief = lr_by_sym.get("IEF.US", {})
    sbc_63_map: dict[date, float | None] = {}
    sbc_126_map: dict[date, float | None] = {}
    spy_lrs: list[float] = []
    ief_lrs: list[float] = []
    for d in sorted(lr_spy):
        if d in lr_ief:
            spy_lrs.append(lr_spy[d])
            ief_lrs.append(lr_ief[d])
            sbc_63_map[d] = (
                _pearson_corr(spy_lrs[-63:], ief_lrs[-63:])
                if len(spy_lrs) >= 63
                else _pearson_corr(spy_lrs, ief_lrs)
            )
            sbc_126_map[d] = (
                _pearson_corr(spy_lrs[-126:], ief_lrs[-126:])
                if len(spy_lrs) >= 126
                else _pearson_corr(spy_lrs, ief_lrs)
            )

    # Precompute causal rolling equity correlation for optional semi pillar vs QQQ / SCHD
    eq_corr_maps: dict[str, dict[date, float | None]] = {}
    if semi_enabled and semi_sym in lr_by_sym:
        lr_semi = lr_by_sym[semi_sym]
        eq_win = cfg.eq_corr_window
        for peer in EQ_CORR_PEERS:
            lr_peer = lr_by_sym.get(peer)
            if not lr_peer:
                continue
            cmap: dict[date, float | None] = {}
            semi_lrs: list[float] = []
            peer_lrs: list[float] = []
            for d in sorted(lr_semi):
                if d in lr_peer:
                    semi_lrs.append(lr_semi[d])
                    peer_lrs.append(lr_peer[d])
                    if len(semi_lrs) >= EQ_CORR_MIN_OBS:
                        cmap[d] = _clipped_eq_corr(semi_lrs[-eq_win:], peer_lrs[-eq_win:])
            eq_corr_maps[peer] = cmap

    crypto_timeline = _build_crypto_4f_timeline(crypto_rows)
    crypto_ptr = 0
    latest_crypto: tuple[float | None, float | None, float | None, float | None] = (
        None,
        None,
        None,
        None,
    )

    cost_rate = oneway_cost_bps / 10_000.0
    cash = 1.0
    shares: dict[str, float] = {}
    pending_targets: dict[str, Decimal] | None = None
    tranche_state: dict[str, Any] | None = None
    active_regime: frozenset[str] | None = None
    initialized = False
    final_weights: dict[str, Decimal] = {}

    out_sessions: list[str] = []
    out_navs: list[float] = []
    out_rets: list[float] = []
    out_slack: dict[str, float] = {}
    out_weights: dict[str, dict[str, float]] = {}
    out_rebal_diags: list[dict[str, Any]] = []
    last_eq_corr_126: dict[str, Any] = {}
    total_turnover = 0.0
    total_cost = 0.0
    rebal_fill_count = 0
    prev_nav = 1.0

    for sess in sessions:
        # 1. Execute prior-close targets at today's open (strictly causal T+1 open fill)
        if pending_targets is not None:
            open_px: dict[str, float] = {}
            for sym in set(shares) | set(pending_targets):
                s_idx = bar_idx_by_sym.get(sym, {}).get(sess)
                if s_idx is not None:
                    bar = bars_by_sym[sym][s_idx]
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
                step_cost = turnover * cost_rate
                cash = open_eq - invested_val - step_cost
                shares = new_shares
                total_turnover += turnover
                total_cost += step_cost
                rebal_fill_count += 1
            pending_targets = None

        # 2. Mark to market at session close
        close_px: dict[str, float] = {}
        active_syms: set[str] = set()
        for sym in eval_syms:
            s_idx = bar_idx_by_sym.get(sym, {}).get(sess)
            if s_idx is not None:
                active_syms.add(sym)
                close_px[sym] = closes_by_sym[sym][s_idx]

        nav = cash + sum(shares[s] * close_px[s] for s in shares if s in close_px)
        shy_mv = shares.get("SHY.US", 0.0) * close_px.get("SHY.US", 0.0)
        slack = min(1.0, max(0.0, (cash + shy_mv) / nav)) if nav > 0.0 else 1.0

        iso = sess.isoformat()
        out_sessions.append(iso)
        out_navs.append(nav)
        out_rets.append(nav / prev_nav - 1.0 if prev_nav > 0.0 else 0.0)
        out_slack[iso] = slack
        if include_weight_history:
            out_weights[iso] = (
                {
                    s: (shares[s] * close_px[s] / nav)
                    for s in sorted(shares)
                    if s in close_px and shares[s] > 0.0
                }
                if nav > 0.0
                else {}
            )
        prev_nav = nav

        # 3. Evaluate on first session or week-end close
        if (not initialized) or (sess in week_ends):
            if (
                crypto_ptr < len(crypto_timeline)
                and sess >= crypto_timeline[crypto_ptr][0].date() - timedelta(days=1)
            ):
                _, cutoff_utc = us_close_and_cutoff(sess)
                while (
                    crypto_ptr < len(crypto_timeline)
                    and crypto_timeline[crypto_ptr][0] <= cutoff_utc
                ):
                    _, ez, cz, nz, iz = crypto_timeline[crypto_ptr]
                    latest_crypto = (ez, cz, nz, iz)
                    crypto_ptr += 1

            shy_idx = bar_idx_by_sym["SHY.US"][sess]
            shy_cs = closes_by_sym["SHY.US"]
            shy_rets: dict[int, float | None] = {
                h: (shy_cs[shy_idx] / shy_cs[shy_idx - h] - 1.0 if shy_idx >= h else None)
                for h in (21, 63, 126, 250)
            }

            day_scores: dict[str, dict[str, float | None]] = {
                k: {}
                for k in (
                    "ret_20d",
                    "ret_21d",
                    "ret_63d",
                    "ret_126d",
                    "ret_250d",
                    "sma_50_gap",
                    "sma_100_gap",
                    "vol_10d",
                    "vol_20d",
                    "vol_60d",
                    "ewm_vol_20",
                    "ewm_vol_60",
                    "downside_vol_20",
                    "downside_vol_60",
                    "tsmom_21",
                    "tsmom_63",
                    "tsmom_126",
                    "tsmom_250",
                    "ewmac_8_32",
                    "ewmac_16_64",
                    "ewmac_32_128",
                    "ewmac_64_256",
                    "sbc_corr_63",
                    "sbc_corr_126",
                    "eq_corr_126",
                )
            }
            day_scores["sbc_corr_63"]["SPY.US"] = sbc_63_map.get(sess)
            day_scores["sbc_corr_126"]["SPY.US"] = sbc_126_map.get(sess)
            if semi_enabled and semi_sym in active_syms:
                for peer in EQ_CORR_PEERS:
                    if peer in active_syms and peer in eq_corr_maps:
                        corr_val = eq_corr_maps[peer].get(sess)
                        if corr_val is not None:
                            day_scores["eq_corr_126"][peer] = corr_val

            for sym in active_syms:
                idx = bar_idx_by_sym[sym][sess]
                cs = closes_by_sym[sym]
                c = cs[idx]
                n_h = idx + 1
                hist_slice = cs[:n_h]
                r20 = c / cs[idx - 20] - 1.0 if idx >= 20 else None
                r21 = c / cs[idx - 21] - 1.0 if idx >= 21 else None
                r63 = c / cs[idx - 63] - 1.0 if idx >= 63 else None
                r126 = c / cs[idx - 126] - 1.0 if idx >= 126 else None
                r250 = c / cs[idx - 250] - 1.0 if idx >= 250 else None
                sma50 = c / statistics.fmean(cs[idx - 49 : n_h]) - 1.0 if n_h >= 50 else None
                sma100 = c / statistics.fmean(cs[idx - 99 : n_h]) - 1.0 if n_h >= 100 else None
                v10 = _compute_log_vol(hist_slice, 10)
                v20 = _compute_log_vol(hist_slice, 20)
                v60 = _compute_log_vol(hist_slice, 60)
                dv20 = _compute_downside_log_vol(hist_slice, 20)
                dv60 = _compute_downside_log_vol(hist_slice, 60)
                ewm_v20 = ewm_v20_by_sym[sym][idx]
                ewm_v60 = ewm_v60_by_sym[sym][idx]
                vol_scale = max(ewm_v60 or v60 or v20 or 0.12, 0.03)
                daily_vol = vol_scale / math.sqrt(252.0)

                def _ts(
                    ret_v: float | None,
                    h: int,
                    vs: float = vol_scale,
                    sr_map: Mapping[int, float | None] = shy_rets,
                ) -> float | None:
                    sr = sr_map[h]
                    if ret_v is None or sr is None:
                        return None
                    return (ret_v - sr) / (vs * math.sqrt(h / 252.0))

                def _ew(
                    f_span: int,
                    s_span: int,
                    min_b: int,
                    s_sym: str = sym,
                    i_pos: int = idx,
                    h_len: int = n_h,
                    px: float = c,
                    dv: float = daily_vol,
                ) -> float | None:
                    if h_len < min_b or px <= 0.0:
                        return None
                    f_v = emas_by_sym[s_sym][f_span][i_pos]
                    s_v = emas_by_sym[s_sym][s_span][i_pos]
                    return (f_v - s_v) / (px * dv * math.sqrt(s_span / 4.0))

                day_scores["ret_20d"][sym] = r20
                day_scores["ret_21d"][sym] = r21
                day_scores["ret_63d"][sym] = r63
                day_scores["ret_126d"][sym] = r126
                day_scores["ret_250d"][sym] = r250
                day_scores["sma_50_gap"][sym] = sma50
                day_scores["sma_100_gap"][sym] = sma100
                day_scores["vol_10d"][sym] = v10
                day_scores["vol_20d"][sym] = v20
                day_scores["vol_60d"][sym] = v60
                day_scores["ewm_vol_20"][sym] = ewm_v20
                day_scores["ewm_vol_60"][sym] = ewm_v60
                day_scores["downside_vol_20"][sym] = dv20
                day_scores["downside_vol_60"][sym] = dv60
                day_scores["tsmom_21"][sym] = _ts(r21, 21)
                day_scores["tsmom_63"][sym] = _ts(r63, 63)
                day_scores["tsmom_126"][sym] = _ts(r126, 126)
                day_scores["tsmom_250"][sym] = _ts(r250, 250)
                day_scores["ewmac_8_32"][sym] = _ew(8, 32, 32)
                day_scores["ewmac_16_64"][sym] = _ew(16, 64, 64)
                day_scores["ewmac_32_128"][sym] = _ew(32, 128, 128)
                day_scores["ewmac_64_256"][sym] = _ew(64, 256, 200)

            fresh_raw, day_meta = _compute_v4_raw_targets_from_scores(
                frozenset(active_syms), day_scores, latest_crypto, cfg
            )
            last_eq_corr_126 = day_meta["eq_corr_126"]
            if include_weight_history:
                out_rebal_diags.append(
                    {
                        "session": iso,
                        "eq_corr_126": day_meta["eq_corr_126"],
                        "unit_vol": day_meta["unit_vol"],
                        "vol_deploy": day_meta["vol_deploy"],
                        "sbc_corr": day_meta["sbc_corr"],
                        "canary_brake": day_meta["canary_brake"],
                        "avg_breadth": day_meta["avg_breadth"],
                        "fresh_targets": dict(fresh_raw),
                    }
                )
            blended_raw, tranche_state, _, _ = _apply_staggered_2w_tranches(
                fresh_raw, tranche_state, staggered_2w=cfg.staggered_2w
            )
            targets = _quantize_budget_v4(blended_raw)
            active_set = frozenset(s for s, qw in targets.items() if qw >= Decimal("0.01"))
            core_active = frozenset(s for s, qw in targets.items() if qw >= Decimal("0.04"))

            actual_w = (
                {s: (shares.get(s, 0.0) * close_px[s] / nav) for s in active_syms if s in close_px}
                if nav > 0.0
                else {}
            )
            diffs = [
                abs(actual_w.get(s, 0.0) - float(targets.get(s, Decimal(0))))
                for s in active_syms
            ]
            max_drift = max(diffs) if diffs else 0.0
            l1_turnover = 0.5 * sum(diffs)
            prev_reg = active_regime if active_regime is not None else frozenset()
            if cfg.min_l1_turnover > 0.0:
                core_changed = core_active != prev_reg
                should_submit = (
                    (not initialized)
                    or (l1_turnover >= cfg.min_l1_turnover)
                    or (max_drift >= cfg.drift_band)
                    or (core_changed and l1_turnover >= 0.5 * cfg.min_l1_turnover)
                )
                next_reg = core_active
            else:
                should_submit = (
                    (not initialized)
                    or (active_set != prev_reg)
                    or (max_drift >= cfg.drift_band)
                )
                next_reg = active_set

            if should_submit:
                initialized = True
                active_regime = next_reg
                pending_targets = targets
                final_weights = targets

    result: dict[str, Any] = {
        "sessions": out_sessions,
        "navs": out_navs,
        "daily_returns": out_rets,
        "defensive_slack": out_slack,
        "final_weights": final_weights,
        "final_tranche_state": tranche_state,
        "final_active_regime": sorted(active_regime) if active_regime is not None else [],
        "eq_corr_126": last_eq_corr_126,
    }
    if include_weight_history:
        result["daily_weights"] = out_weights
        result["rebal_diagnostics"] = out_rebal_diags
        result["total_turnover"] = total_turnover
        result["total_cost"] = total_cost
        result["rebal_fill_count"] = rebal_fill_count
    return result
