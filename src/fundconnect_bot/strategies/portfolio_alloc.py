"""BoB #1 Monthly Causal Portfolio Allocator (`ActiveRisk-HRP`, `HRP-Strategic`, `MinVar-LW`) & Sleeve History Store.

Implements Blind-Lockbox-promoted F2 (`active_risk_hrp` / `CS1_ActiveRisk_HRP`, 3 DOF),
Track 1 W2 (`hrp_strategic`), and Track 1 W1 (`minvar_lw`) purely with stdlib + NumPy
(zero `scipy` or external TradeMaster dependencies):
- 5-day overlapping cumulative returns to eliminate the 12-hour US/HK close-asynchronicity bias.
- Exact analytical Ledoit & Wolf (2004) linear shrinkage covariance (`ledoit_wolf_cov`).
- Invested-only Active-Risk Volatility scaling (`build_active_risk_lw_cov` / `active_risk_hrp`):
  scales each sleeve's annualized volatility by `1 / max(1 - mean_slack_126d, 0.35)` while
  preserving the 5d-overlap Ledoit-Wolf correlation matrix to eliminate the HRP cash-parking trap.
- Exact Lopez de Prado (2016) Hierarchical Risk Parity (`solve_hrp`): single-linkage clustering,
  quasi-diagonalization, recursive inverse-variance bisection, and exact bounded simplex projection.
- Long-only projected-gradient Ledoit-Wolf Minimum Variance (`solve_minvar_lw` / `minvar_lw`).
- Legacy `hrp_strategic` overlays: excess defensive-slack recycling (`apply_excess_slack_recycling`)
  and Rattray et al. (2020) asymmetric 126d negative-trend guard (`apply_rattray_negative_trend_damp`).
- Monthly boundary trigger + 3% drift-band gating (`compute_bob1_monthly_allocation`).
- Self-contained causal daily sleeve NAV & defensive-slack tracker (`SleeveHistoryStore` /
  `update_or_bootstrap_sleeve_history`) persisted in `state/bob1_sleeve_history.json` with
  first-run bootstrap directly from local cached US+HK Parquet tables.
"""

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from ..config import (
    HK_DEFENSIVE_SYMBOL,
    US_DEFENSIVE_SYMBOL,
    US_EQUITY_STOCKS,
    SleeveWeights,
)
from ..data.calendars import latest_completed_session, next_market_session, week_end_sessions
from ..data.cryptoracle import load_or_fetch_cryptoracle_btc
from ..data.indexone import (
    HkBarRecord,
    UsBarRecord,
    load_hk_eod_from_cache,
    load_us_dataset_from_cache,
)
from ..data.tushare import load_hk_tushare_from_cache
from . import us_macro as _us_macro_mod
from . import us_quality_mom as _us_sqm_mod
from .hk_bluechip import build_hk_bluechip_v2_evaluator
from .hk_etf import build_hk_etf_v2_evaluator

type FloatArray = NDArray[np.float64]
AllocatorMode = Literal["active_risk_hrp", "hrp_strategic", "minvar_lw"]
VALID_ALLOCATOR_MODES: tuple[AllocatorMode, ...] = (
    "active_risk_hrp",
    "hrp_strategic",
    "minvar_lw",
)
DEFAULT_ACTIVE_VOL_FLOOR: float = 0.35


def parse_allocator_mode(
    raw: Any,
    *,
    default: AllocatorMode = "hrp_strategic",
) -> AllocatorMode:
    """Validate and narrow an allocator mode value to `AllocatorMode`."""
    if raw is None:
        return default
    mode_str = str(raw).strip()
    if mode_str == "active_risk_hrp":
        return "active_risk_hrp"
    if mode_str == "hrp_strategic":
        return "hrp_strategic"
    if mode_str == "minvar_lw":
        return "minvar_lw"
    raise ValueError(
        f"Unsupported allocator_mode: {raw!r}; expected one of {VALID_ALLOCATOR_MODES}"
    )

SLEEVE_KEYS: tuple[str, ...] = ("us_macro", "us_sqm", "hk_etf", "hk_bluechip")
SLEEVE_ALIASES: Mapping[str, str] = {
    "us_macro": "us_macro",
    "us_aw": "us_macro",
    "us_macro_allweather_v1": "us_macro",
    "us_macro_v4": "us_macro",
    "us_sqm": "us_sqm",
    "us_sector_quality_mom_v1": "us_sqm",
    "us_sqm_v2": "us_sqm",
    "hk_etf": "hk_etf",
    "hk_etf_southbound_rot_v1": "hk_etf",
    "hk_etf_v2": "hk_etf",
    "hk_bluechip": "hk_bluechip",
    "hk_bc": "hk_bluechip",
    "hk_southbound_bluechip_v1": "hk_bluechip",
    "hk_bluechip_v2": "hk_bluechip",
}
DEFAULT_WARMUP_PRIOR: tuple[float, float, float, float] = (0.35, 0.35, 0.20, 0.10)
SLEEVE_ONEWAY_COST: Mapping[str, float] = {
    "us_macro": 100e-6,
    "us_sqm": 100e-6,
    "hk_etf": 140e-6,
    "hk_bluechip": 1160e-6,
}
HISTORY_SCHEMA_ID = "fundconnect-bob1-sleeve-history/v1"
ALLOC_STATE_SCHEMA_ID = "fundconnect-bob1-alloc-state/v1"
_WEIGHT_QUANT = Decimal("0.00000001")
_ONE_FIXED8 = Decimal("1.00000000")


# ---------------------------------------------------------------------------
# 1. Core Covariance, HRP, MinVar-LW, Slack Recycling & Rattray Trend Math
# ---------------------------------------------------------------------------


def overlap_k_returns(
    daily_returns: FloatArray | Sequence[Sequence[float]],
    k: int = 5,
) -> FloatArray:
    """Compute k-day overlapping cumulative returns scaled by `1/sqrt(k)` to daily variance units."""
    arr = np.asarray(daily_returns, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D return matrix (n_days, n_sleeves), got shape {arr.shape}")
    n = arr.shape[0]
    if k <= 1 or n < k + 2:
        return arr.copy()
    log_r = np.log1p(np.clip(arr, -0.99, None))
    cs = np.vstack([np.zeros((1, arr.shape[1]), dtype=np.float64), np.cumsum(log_r, axis=0)])
    k_log = cs[k:] - cs[:-k]
    return np.asarray(np.expm1(k_log) / math.sqrt(float(k)), dtype=np.float64)


def ledoit_wolf_cov(
    overlap_5d_returns: FloatArray | Sequence[Sequence[float]],
) -> FloatArray:
    """Exact Ledoit & Wolf (2004) analytical linear shrinkage covariance toward scaled identity."""
    x = np.asarray(overlap_5d_returns, dtype=np.float64)
    if x.ndim != 2:
        raise ValueError(f"Expected 2D return matrix, got shape {x.shape}")
    n, p = x.shape
    if n < 5:
        return np.asarray(np.eye(p, dtype=np.float64) * (0.12**2 / 252.0), dtype=np.float64)
    xc = x - np.mean(x, axis=0, keepdims=True)
    s_mat = (xc.T @ xc) / float(n)
    mu = float(np.trace(s_mat)) / float(p)
    f_mat = mu * np.eye(p, dtype=np.float64)
    delta2 = float(np.sum((s_mat - f_mat) ** 2))
    if delta2 <= 1e-18:
        return np.asarray(f_mat, dtype=np.float64)
    beta2_sum = 0.0
    for i in range(n):
        xi = xc[i : i + 1, :]
        m_mat = xi.T @ xi - s_mat
        beta2_sum += float(np.sum(m_mat * m_mat))
    beta2 = min(delta2, beta2_sum / float(n * n))
    shrink = max(0.0, min(1.0, beta2 / delta2))
    return np.asarray((1.0 - shrink) * s_mat + shrink * f_mat, dtype=np.float64)


def build_annualized_lw_cov(
    daily_returns: FloatArray | Sequence[Sequence[float]],
    *,
    lookback: int = 126,
    overlap_k: int = 5,
    vol_floor: float = 0.05,
) -> FloatArray:
    """Compute annualized Ledoit-Wolf covariance on trailing `lookback` daily returns (5d overlap)."""
    r_mat = np.asarray(daily_returns, dtype=np.float64)
    if r_mat.ndim != 2:
        raise ValueError(f"Expected 2D daily return matrix, got shape {r_mat.shape}")
    win = r_mat[-lookback:] if r_mat.shape[0] > lookback else r_mat
    x_ov = overlap_k_returns(win, k=overlap_k)
    cov_raw = ledoit_wolf_cov(x_ov) * 252.0
    vols_raw = np.sqrt(np.maximum(np.diag(cov_raw), 1e-10))
    corr = cov_raw / np.outer(vols_raw, vols_raw)
    vols = np.maximum(vols_raw, vol_floor)
    return np.asarray(corr * np.outer(vols, vols), dtype=np.float64)


def build_active_risk_lw_cov(
    daily_returns: FloatArray | Sequence[Sequence[float]],
    daily_slacks: FloatArray | Sequence[Sequence[float]],
    *,
    lookback: int = 126,
    overlap_k: int = 5,
    vol_floor: float = 0.05,
    active_vol_floor: float = DEFAULT_ACTIVE_VOL_FLOOR,
) -> FloatArray:
    """Build annualized Ledoit-Wolf covariance with Invested-Only Active-Risk Volatility scaling.

    Each sleeve's annualized Ledoit-Wolf volatility `sigma_i` (already floored at `vol_floor`) is
    scaled by `1 / max(1 - mean_slack_i, active_vol_floor)` over the trailing `lookback` sessions
    while preserving the 5d-overlap Ledoit-Wolf correlation matrix. This eliminates the HRP
    low-volatility cash-parking trap at its mathematical root without post-hoc turnover overlays.
    """
    if not (0.0 < active_vol_floor <= 1.0):
        raise ValueError(f"active_vol_floor must lie in (0, 1], got {active_vol_floor}")
    cov = build_annualized_lw_cov(
        daily_returns,
        lookback=lookback,
        overlap_k=overlap_k,
        vol_floor=vol_floor,
    )
    p = int(cov.shape[0])
    s_mat = np.asarray(daily_slacks, dtype=np.float64)
    if s_mat.ndim != 2 or int(s_mat.shape[1]) != p:
        raise ValueError(f"Expected 2D daily_slacks with {p} columns, got shape {s_mat.shape}")
    if int(s_mat.shape[0]) == 0:
        mean_slack = np.zeros(p, dtype=np.float64)
    else:
        win_s = s_mat[-lookback:] if int(s_mat.shape[0]) > lookback else s_mat
        mean_slack = np.clip(np.mean(win_s, axis=0), 0.0, 1.0)
    vols = np.sqrt(np.maximum(np.diag(cov), 1e-10))
    corr = cov / np.outer(vols, vols)
    invested_frac = np.maximum(1.0 - mean_slack, float(active_vol_floor))
    active_vols = vols / invested_frac
    return np.asarray(corr * np.outer(active_vols, active_vols), dtype=np.float64)


def project_bounded_simplex(
    weights: FloatArray | Sequence[float],
    min_w: float = 0.05,
    max_w: float = 0.60,
    target_sum: float = 1.0,
) -> FloatArray:
    """Exact Euclidean projection onto `{w : min_w <= w_i <= max_w, sum(w) == target_sum}`."""
    w = np.asarray(weights, dtype=np.float64)
    p = int(w.shape[0])
    if p == 0:
        return w.copy()
    if p * min_w > target_sum + 1e-12 or p * max_w < target_sum - 1e-12:
        raise ValueError(
            f"Infeasible box simplex bounds [{min_w}, {max_w}] for p={p}, target_sum={target_sum}"
        )
    if (
        abs(float(np.sum(w)) - target_sum) <= 1e-12
        and bool(np.all(w >= min_w - 1e-12))
        and bool(np.all(w <= max_w + 1e-12))
    ):
        clipped = np.clip(w, min_w, max_w)
        return np.asarray(clipped * (target_sum / float(np.sum(clipped))), dtype=np.float64)

    lo = float(np.min(w - max_w)) - 1.0
    hi = float(np.max(w - min_w)) + 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if float(np.sum(np.clip(w - mid, min_w, max_w))) > target_sum:
            lo = mid
        else:
            hi = mid
    proj = np.clip(w - 0.5 * (lo + hi), min_w, max_w)
    return np.asarray(proj, dtype=np.float64)


def solve_hrp(
    cov: FloatArray | Sequence[Sequence[float]],
    min_w: float = 0.05,
    max_w: float = 0.60,
) -> FloatArray:
    """Lopez de Prado (2016) Hierarchical Risk Parity (pure NumPy, zero `scipy` dependency).

    Performs single-linkage hierarchical clustering on correlation distance `sqrt(0.5 * (1 - rho))`,
    quasi-diagonalization, recursive inverse-variance bisection, and exact bounded box projection
    onto `[min_w, max_w]` with sum `1.0`.
    """
    c_mat = np.asarray(cov, dtype=np.float64)
    if c_mat.ndim != 2 or c_mat.shape[0] != c_mat.shape[1]:
        raise ValueError(f"Expected square covariance matrix, got shape {c_mat.shape}")
    p = int(c_mat.shape[0])
    if p == 1:
        return np.array([1.0], dtype=np.float64)

    vols = np.sqrt(np.maximum(np.diag(c_mat), 1e-12))
    corr = np.clip(c_mat / np.outer(vols, vols), -1.0, 1.0)
    dist = np.sqrt(np.maximum(0.0, 0.5 * (1.0 - corr)))

    # Single-linkage agglomerative clustering + quasi-diagonal leaf ordering
    clusters: list[list[int]] = [[i] for i in range(p)]
    while len(clusters) > 1:
        best_pair = (0, 1)
        best_d = float("inf")
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                d_ij = min(float(dist[a, b]) for a in clusters[i] for b in clusters[j])
                if d_ij < best_d:
                    best_d = d_ij
                    best_pair = (i, j)
        ci, cj = best_pair
        merged = clusters[ci] + clusters[cj]
        clusters = [c for idx, c in enumerate(clusters) if idx not in (ci, cj)] + [merged]
    order = clusters[0]

    # Recursive inverse-variance portfolio (IVP) bisection
    w = np.ones(p, dtype=np.float64)
    items: list[list[int]] = [order]
    while items:
        next_items: list[list[int]] = []
        for sub in items:
            if len(sub) <= 1:
                continue
            mid = len(sub) // 2
            left, right = sub[:mid], sub[mid:]

            def _cluster_var(idxs: list[int]) -> float:
                sub_c = c_mat[np.ix_(idxs, idxs)]
                iv = 1.0 / np.maximum(np.diag(sub_c), 1e-12)
                iv /= float(np.sum(iv))
                return float(iv @ sub_c @ iv)

            v_l = _cluster_var(left)
            v_r = _cluster_var(right)
            alpha = 1.0 - v_l / max(v_l + v_r, 1e-18)
            for idx in left:
                w[idx] *= alpha
            for idx in right:
                w[idx] *= 1.0 - alpha
            if len(left) > 1:
                next_items.append(left)
            if len(right) > 1:
                next_items.append(right)
        items = next_items

    w /= float(np.sum(w))
    return project_bounded_simplex(w, min_w=min_w, max_w=max_w, target_sum=1.0)


def solve_minvar_lw(
    cov: FloatArray | Sequence[Sequence[float]],
    min_w: float = 0.05,
    max_w: float = 0.60,
) -> FloatArray:
    """Projected-gradient long-only Minimum Variance portfolio on `[min_w, max_w]` simplex."""
    c_mat = np.asarray(cov, dtype=np.float64)
    if c_mat.ndim != 2 or c_mat.shape[0] != c_mat.shape[1]:
        raise ValueError(f"Expected square covariance matrix, got shape {c_mat.shape}")
    p = int(c_mat.shape[0])
    if p == 1:
        return np.array([1.0], dtype=np.float64)
    eig_max = float(np.max(np.linalg.eigvalsh(c_mat)))
    lr = 0.5 / max(eig_max, 1e-10)
    w = np.full(p, 1.0 / float(p), dtype=np.float64)
    for _ in range(300):
        grad = c_mat @ w
        w_new = w - lr * grad
        w_proj = project_bounded_simplex(w_new, min_w=min_w, max_w=max_w, target_sum=1.0)
        if float(np.max(np.abs(w_proj - w))) < 1e-10:
            w = w_proj
            break
        w = w_proj
    return np.asarray(w / float(np.sum(w)), dtype=np.float64)


def minvar_lw(
    daily_returns: FloatArray | Sequence[Sequence[float]],
    *,
    lookback: int = 126,
    overlap_k: int = 5,
    min_w: float = 0.05,
    max_w: float = 0.60,
    vol_floor: float = 0.05,
) -> FloatArray:
    """End-to-end Track 1 W1 Ledoit-Wolf Shrunk Minimum Variance weights from daily returns."""
    cov = build_annualized_lw_cov(
        daily_returns,
        lookback=lookback,
        overlap_k=overlap_k,
        vol_floor=vol_floor,
    )
    return solve_minvar_lw(cov, min_w=min_w, max_w=max_w)


def active_risk_hrp(
    daily_returns: FloatArray | Sequence[Sequence[float]],
    daily_slacks: FloatArray | Sequence[Sequence[float]],
    *,
    lookback: int = 126,
    overlap_k: int = 5,
    min_w: float = 0.05,
    max_w: float = 0.60,
    vol_floor: float = 0.05,
    active_vol_floor: float = DEFAULT_ACTIVE_VOL_FLOOR,
) -> FloatArray:
    """End-to-end F2 (`CS1_ActiveRisk_HRP`, 3 DOF) target weights from daily returns & slacks."""
    cov_active = build_active_risk_lw_cov(
        daily_returns,
        daily_slacks,
        lookback=lookback,
        overlap_k=overlap_k,
        vol_floor=vol_floor,
        active_vol_floor=active_vol_floor,
    )
    return solve_hrp(cov_active, min_w=min_w, max_w=max_w)


def apply_excess_slack_recycling(
    weights: FloatArray | Sequence[float],
    slack_5d: FloatArray | Sequence[float],
    *,
    thresh: float = 0.45,
    strength: float = 0.50,
    min_w: float = 0.05,
    max_w: float = 0.60,
) -> FloatArray:
    """Recycle excess idle defensive cash/MMF slack (`> thresh`) toward active sleeves.

    ONLY recycles when at least one sleeve has `excess > 0.01` AND at least one active sleeve
    exists with `slack <= thresh` (preventing re-leveraging during synchronized global risk-off).
    """
    w = np.asarray(weights, dtype=np.float64).copy()
    sl = np.asarray(slack_5d, dtype=np.float64)
    excess = np.maximum(0.0, sl - thresh)
    active_mask = sl <= thresh
    if bool(np.any(excess > 0.01)) and bool(np.any(active_mask)):
        freed = w * (excess * strength)
        freed_tot = float(np.sum(freed))
        w = w - freed
        rec_w = np.where(active_mask, w, 0.0)
        rec_sum = float(np.sum(rec_w))
        w = w + freed_tot * (rec_w / rec_sum) if rec_sum > 1e-8 else w + freed
        w = project_bounded_simplex(w, min_w=min_w, max_w=max_w, target_sum=1.0)
    return np.asarray(w, dtype=np.float64)


def apply_rattray_negative_trend_damp(
    weights: FloatArray | Sequence[float],
    cum_ret_126d: FloatArray | Sequence[float],
    *,
    max_damp: float = 0.35,
    min_w: float = 0.05,
    max_w: float = 0.60,
) -> tuple[FloatArray, float]:
    """Rattray et al. (2020) asymmetric negative-trend guard.

    Returns `(sleeve_weights, shy_overflow_weight)`.
    - Sleeves with negative trailing 126d cumulative return receive penalty
      `max(1 - max_damp, 1 + 5 * cum_ret)`.
    - If at least one sleeve has `cum_ret >= 0`, renormalizes multiplicatively and projects onto
      `[min_w, max_w]` with `shy_overflow = 0.0`.
    - If ALL sleeves have `cum_ret < 0`, does NOT re-lever into losing sleeves and routes the
      released weight `1.0 - sum(damped)` cleanly into `shy_overflow`.
    """
    w = np.asarray(weights, dtype=np.float64)
    cum_r = np.asarray(cum_ret_126d, dtype=np.float64)
    pen = np.where(cum_r < 0.0, np.maximum(1.0 - max_damp, 1.0 + cum_r * 5.0), 1.0)
    damped = w * pen
    if bool(np.any(cum_r >= 0.0)):
        tot = float(np.sum(damped))
        if tot > 1e-12:
            damped = damped / tot
        proj = project_bounded_simplex(damped, min_w=min_w, max_w=max_w, target_sum=1.0)
        return proj, 0.0
    shy_overflow = max(0.0, 1.0 - float(np.sum(damped)))
    return np.asarray(damped, dtype=np.float64), shy_overflow


# ---------------------------------------------------------------------------
# 2. Allocation State, Decision Models & Monthly Causal Entry Point
# ---------------------------------------------------------------------------


def _canonicalize_sleeve_map(raw: Mapping[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in raw.items():
        canon = SLEEVE_ALIASES.get(str(k))
        if canon is not None:
            out[canon] = float(v)
    return out


def _quantize_allocation(
    sleeve_w: Sequence[float],
    shy_w: float,
) -> tuple[dict[str, Decimal], Decimal]:
    """Convert 4 sleeve floats + `shy_overflow` into exact Fixed8 Decimals summing to `1.00000000`."""
    vals = [max(0.0, float(x)) for x in sleeve_w] + [max(0.0, float(shy_w))]
    tot = sum(vals)
    if tot <= 1e-12:
        vals = [*DEFAULT_WARMUP_PRIOR, 0.0]
        tot = 1.0
    normed = [v / tot for v in vals]
    decs = [Decimal(f"{v:.10f}").quantize(_WEIGHT_QUANT, rounding=ROUND_DOWN) for v in normed]
    rem = _ONE_FIXED8 - sum(decs, Decimal(0))
    if rem != Decimal(0):
        best_idx = max(range(len(decs)), key=lambda i: (decs[i], -i))
        decs[best_idx] += rem
    out_sleeves = {k: decs[i] for i, k in enumerate(SLEEVE_KEYS)}
    return out_sleeves, decs[4]


@dataclass(frozen=True)
class AllocationState:
    """Persisted state for monthly causal BoB #1 portfolio allocation."""

    current_weights: dict[str, Decimal]
    shy_overflow_weight: Decimal = Decimal("0.00000000")
    last_eval_month: str | None = None
    last_eval_asof: str | None = None
    last_rebalance_asof: str | None = None
    allocator_mode: AllocatorMode = "hrp_strategic"
    prior_state: dict[str, Any] | None = None

    def to_shallow_dict(self) -> dict[str, Any]:
        """Serialize core allocation fields without `prior_state` (O(1) bounded snapshot)."""
        return {
            "schema_id": ALLOC_STATE_SCHEMA_ID,
            "allocator_mode": self.allocator_mode,
            "current_weights": {k: f"{self.current_weights[k]:.8f}" for k in SLEEVE_KEYS},
            "shy_overflow_weight": f"{self.shy_overflow_weight:.8f}",
            "last_eval_month": self.last_eval_month,
            "last_eval_asof": self.last_eval_asof,
            "last_rebalance_asof": self.last_rebalance_asof,
        }

    def to_dict(self) -> dict[str, Any]:
        out = self.to_shallow_dict()
        if self.prior_state is not None:
            out["prior_state"] = {
                str(k): v for k, v in self.prior_state.items() if str(k) != "prior_state"
            }
        return out

    def prior_allocation_state(self) -> AllocationState | None:
        """Deserialize the pre-evaluation prior snapshot if present (for same-day idempotency)."""
        if self.prior_state is None:
            return None
        return AllocationState.from_dict(self.prior_state)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> AllocationState:
        raw_w = raw.get("current_weights") or {}
        if not isinstance(raw_w, Mapping):
            raise ValueError("AllocationState.current_weights must be a mapping")
        canon_f = _canonicalize_sleeve_map(raw_w)
        missing = [k for k in SLEEVE_KEYS if k not in canon_f]
        if missing:
            raise ValueError(f"AllocationState missing sleeve weights: {missing}")
        weights_dec = {
            k: Decimal(str(raw_w.get(k, f"{canon_f[k]:.8f}"))).quantize(_WEIGHT_QUANT)
            for k in SLEEVE_KEYS
        }
        shy_dec = Decimal(str(raw.get("shy_overflow_weight", "0.00000000"))).quantize(_WEIGHT_QUANT)
        mode = parse_allocator_mode(raw.get("allocator_mode"), default="hrp_strategic")
        raw_prior = raw.get("prior_state")
        prior_clean: dict[str, Any] | None = None
        if isinstance(raw_prior, Mapping):
            prior_clean = {
                str(k): v for k, v in raw_prior.items() if str(k) != "prior_state"
            }
        return cls(
            current_weights=weights_dec,
            shy_overflow_weight=shy_dec,
            last_eval_month=str(raw["last_eval_month"]) if raw.get("last_eval_month") else None,
            last_eval_asof=str(raw["last_eval_asof"]) if raw.get("last_eval_asof") else None,
            last_rebalance_asof=(
                str(raw["last_rebalance_asof"]) if raw.get("last_rebalance_asof") else None
            ),
            allocator_mode=mode,
            prior_state=prior_clean,
        )


def save_allocation_state(state: AllocationState, path: Path) -> Path:
    """Atomically persist `AllocationState` JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(state.to_dict(), indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    return path


def load_allocation_state(path: Path) -> AllocationState | None:
    """Load `AllocationState` from JSON if it exists, else return `None`."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return AllocationState.from_dict(raw)


@dataclass(frozen=True)
class AllocationDecision:
    """Output of `compute_bob1_monthly_allocation`."""

    sleeve_weights: dict[str, Decimal]
    shy_overflow_weight: Decimal
    updated_state: AllocationState
    diagnostics: dict[str, Any]

    def to_sleeve_weights(self) -> SleeveWeights:
        """Convert to `SleeveWeights` (requires `shy_overflow_weight == 0`)."""
        if self.shy_overflow_weight > Decimal(0):
            raise ValueError(
                f"Cannot convert to 4-sleeve SleeveWeights when shy_overflow_weight="
                f"{self.shy_overflow_weight} > 0"
            )
        return SleeveWeights(
            us_macro=self.sleeve_weights["us_macro"],
            us_sqm=self.sleeve_weights["us_sqm"],
            hk_etf=self.sleeve_weights["hk_etf"],
            hk_bluechip=self.sleeve_weights["hk_bluechip"],
        )


# ---------------------------------------------------------------------------
# 3. Self-Contained Causal Sleeve History Store & Standalone Cache Bootstrap
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveDayRecord:
    """One union trading session's mark-to-market NAV, daily return, and defensive slack."""

    session: date
    nav: dict[str, float]
    daily_return: dict[str, float]
    defensive_slack: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.session.isoformat(),
            "nav": {k: round(float(self.nav[k]), 8) for k in SLEEVE_KEYS},
            "daily_return": {k: round(float(self.daily_return[k]), 10) for k in SLEEVE_KEYS},
            "defensive_slack": {k: round(float(self.defensive_slack[k]), 6) for k in SLEEVE_KEYS},
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> SleeveDayRecord:
        d = date.fromisoformat(str(raw["date"]))
        nav_m = _canonicalize_sleeve_map(raw["nav"])
        ret_m = _canonicalize_sleeve_map(raw["daily_return"])
        sl_m = _canonicalize_sleeve_map(raw["defensive_slack"])
        return cls(
            session=d,
            nav={k: float(nav_m[k]) for k in SLEEVE_KEYS},
            daily_return={k: float(ret_m[k]) for k in SLEEVE_KEYS},
            defensive_slack={k: float(sl_m[k]) for k in SLEEVE_KEYS},
        )


@dataclass
class SleeveHistoryStore:
    """Self-contained causal daily sleeve return & defensive-slack ledger."""

    records: list[SleeveDayRecord] = field(default_factory=list)
    last_holdings: dict[str, dict[str, Any]] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def last_date(self) -> date | None:
        return self.records[-1].session if self.records else None

    def slice_up_to(self, asof_date: date) -> list[SleeveDayRecord]:
        """Return strictly PIT-causal records with `session <= asof_date`."""
        return [r for r in self.records if r.session <= asof_date]

    def to_arrays(
        self,
        asof_date: date | None = None,
    ) -> tuple[tuple[date, ...], FloatArray, FloatArray]:
        """Extract `(dates, daily_returns[n, 4], defensive_slack[n, 4])` strictly `<= asof_date`."""
        recs = self.slice_up_to(asof_date) if asof_date is not None else list(self.records)
        if not recs:
            return (
                (),
                np.zeros((0, len(SLEEVE_KEYS)), dtype=np.float64),
                np.zeros((0, len(SLEEVE_KEYS)), dtype=np.float64),
            )
        dates = tuple(r.session for r in recs)
        rets = np.array(
            [[r.daily_return[k] for k in SLEEVE_KEYS] for r in recs],
            dtype=np.float64,
        )
        slacks = np.array(
            [[r.defensive_slack[k] for k in SLEEVE_KEYS] for r in recs],
            dtype=np.float64,
        )
        return dates, rets, slacks

    def append_record(self, rec: SleeveDayRecord) -> None:
        """Append or replace a daily record, keeping `records` strictly sorted by date."""
        if self.records and rec.session > self.records[-1].session:
            self.records.append(rec)
            return
        by_date = {r.session: r for r in self.records}
        by_date[rec.session] = rec
        self.records = [by_date[d] for d in sorted(by_date)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_id": HISTORY_SCHEMA_ID,
            "sleeves": list(SLEEVE_KEYS),
            "updated_asof": self.records[-1].session.isoformat() if self.records else None,
            "record_count": len(self.records),
            "records": [r.to_dict() for r in self.records],
            "last_holdings": self.last_holdings,
            "metadata": self.metadata,
        }

    def save(self, path: Path) -> Path:
        """Atomically persist history JSON (e.g. `state/bob1_sleeve_history.json`)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
        return path

    @classmethod
    def load(cls, path: Path) -> SleeveHistoryStore:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("schema_id") != HISTORY_SCHEMA_ID:
            raise ValueError(f"Unsupported sleeve history schema_id: {raw.get('schema_id')}")
        recs = [SleeveDayRecord.from_dict(item) for item in raw.get("records", [])]
        recs.sort(key=lambda r: r.session)
        return cls(
            records=recs,
            last_holdings=dict(raw.get("last_holdings") or {}),
            metadata=dict(raw.get("metadata") or {}),
        )

    @classmethod
    def from_nav_and_slack(
        cls,
        sessions: Sequence[date | str],
        nav_by_sleeve: Mapping[str, Sequence[float]],
        slack_by_sleeve: Mapping[str, Sequence[float]],
    ) -> SleeveHistoryStore:
        """Build a `SleeveHistoryStore` directly from aligned session NAV & slack series."""
        canon_nav: dict[str, list[float]] = {}
        canon_sl: dict[str, list[float]] = {}
        for k, vals in nav_by_sleeve.items():
            ck = SLEEVE_ALIASES.get(str(k))
            if ck is not None:
                canon_nav[ck] = [float(x) for x in vals]
        for k, vals in slack_by_sleeve.items():
            ck = SLEEVE_ALIASES.get(str(k))
            if ck is not None:
                canon_sl[ck] = [float(x) for x in vals]
        missing = [k for k in SLEEVE_KEYS if k not in canon_nav or k not in canon_sl]
        if missing:
            raise ValueError(f"Missing sleeve series for {missing}")

        parsed_dates = [
            d if isinstance(d, date) else date.fromisoformat(str(d)) for d in sessions
        ]
        if len(parsed_dates) != len(set(parsed_dates)):
            raise ValueError("Duplicate session dates in SleeveHistoryStore.from_nav_and_slack")
        for k in SLEEVE_KEYS:
            if len(canon_nav[k]) != len(parsed_dates) or len(canon_sl[k]) != len(parsed_dates):
                raise ValueError(
                    f"Length mismatch for sleeve {k}: expected {len(parsed_dates)} sessions"
                )
        records: list[SleeveDayRecord] = []
        for i, d in enumerate(parsed_dates):
            nav_i = {k: canon_nav[k][i] for k in SLEEVE_KEYS}
            sl_i = {k: min(1.0, max(0.0, canon_sl[k][i])) for k in SLEEVE_KEYS}
            if i == 0:
                ret_i = dict.fromkeys(SLEEVE_KEYS, 0.0)
            else:
                ret_i = {
                    k: (canon_nav[k][i] / canon_nav[k][i - 1] - 1.0)
                    if canon_nav[k][i - 1] > 0.0
                    else 0.0
                    for k in SLEEVE_KEYS
                }
            records.append(
                SleeveDayRecord(
                    session=d,
                    nav=nav_i,
                    daily_return=ret_i,
                    defensive_slack=sl_i,
                )
            )
        return cls(records=records)


def _extract_history_arrays(
    history: SleeveHistoryStore | Sequence[SleeveDayRecord] | Mapping[str, Any],
    asof_date: date,
) -> tuple[tuple[date, ...], FloatArray, FloatArray]:
    if isinstance(history, SleeveHistoryStore):
        return history.to_arrays(asof_date=asof_date)
    if isinstance(history, Mapping):
        if "records" in history:
            store = SleeveHistoryStore(
                records=[SleeveDayRecord.from_dict(r) for r in history["records"]]
            )
            return store.to_arrays(asof_date=asof_date)
        if "sessions" in history and "nav" in history and "defensive_slack" in history:
            store = SleeveHistoryStore.from_nav_and_slack(
                history["sessions"], history["nav"], history["defensive_slack"]
            )
            return store.to_arrays(asof_date=asof_date)
        raise ValueError("Unsupported sleeve_nav_history mapping structure")
    store = SleeveHistoryStore(records=list(history))
    return store.to_arrays(asof_date=asof_date)


def compute_bob1_monthly_allocation(
    asof_date: date,
    sleeve_nav_history: SleeveHistoryStore | Sequence[SleeveDayRecord] | Mapping[str, Any],
    prev_allocation_state: AllocationState | Mapping[str, Any] | None = None,
    *,
    current_portfolio_sleeve_weights: Mapping[str, float] | None = None,
    mode: AllocatorMode = "hrp_strategic",
    lookback: int = 126,
    overlap_k: int = 5,
    min_w: float = 0.05,
    max_w: float = 0.60,
    vol_floor: float = 0.05,
    active_vol_floor: float = DEFAULT_ACTIVE_VOL_FLOOR,
    warmup: int = 25,
    slack_window: int = 5,
    excess_slack_thresh: float = 0.45,
    excess_slack_strength: float = 0.50,
    rattray_lookback: int = 126,
    rattray_max_damp: float = 0.35,
    drift_band: float = 0.03,
    warmup_prior: Mapping[str, float] | None = None,
    force_evaluate: bool = False,
) -> AllocationDecision:
    """Compute BoB #1 monthly causal portfolio sleeve allocation strictly using data `<= asof_date`.

    Supports three causal allocator modes:
    - `active_risk_hrp` (F2 / `CS1_ActiveRisk_HRP`, 3 DOF): 5d-overlap Ledoit-Wolf covariance with
      invested-only active-risk volatility scaling (`1 / max(1 - mean_slack_126d, active_vol_floor)`)
      and pure Lopez de Prado HRP `[min_w, max_w]` with zero Rattray/slack overlays (`shy_overflow=0`).
    - `hrp_strategic`: Legacy Track 1 W2 HRP with excess slack recycling and Rattray 126d trend guard.
    - `minvar_lw`: Legacy Track 1 W1 Ledoit-Wolf Minimum Variance.

    Triggers re-evaluation on monthly boundaries (`asof_date.strftime("%Y-%m") != prev_eval_month`)
    or on first initialization (`prev_allocation_state is None`), and applies the `3%` drift band
    (`max(|w_target - w_current|) >= drift_band`) before switching live sleeve weights.
    """
    mode = parse_allocator_mode(mode)
    if not (0.0 < active_vol_floor <= 1.0):
        raise ValueError(f"active_vol_floor must lie in (0, 1], got {active_vol_floor}")

    prev_state: AllocationState | None
    if prev_allocation_state is None:
        prev_state = None
    elif isinstance(prev_allocation_state, AllocationState):
        prev_state = prev_allocation_state
    else:
        prev_state = AllocationState.from_dict(prev_allocation_state)

    asof_ym = f"{asof_date.year:04d}-{asof_date.month:02d}"
    is_monthly_boundary = (
        prev_state is None
        or prev_state.last_eval_month is None
        or prev_state.last_eval_month != asof_ym
    )

    dates, rets_all, slacks_all = _extract_history_arrays(sleeve_nav_history, asof_date)
    # Index 0 is the anchor session (return = 0.0); actual return observations are rets_all[1:]
    n_sessions = len(dates)
    n_return_obs = max(0, n_sessions - 1)
    effective_rets = rets_all[1:] if n_sessions > 1 else rets_all

    if not is_monthly_boundary and not force_evaluate and prev_state is not None:
        return AllocationDecision(
            sleeve_weights=dict(prev_state.current_weights),
            shy_overflow_weight=prev_state.shy_overflow_weight,
            updated_state=prev_state,
            diagnostics={
                "asof_date": asof_date.isoformat(),
                "eval_month": asof_ym,
                "mode": mode,
                "action": "RETAINED_INTRA_MONTH",
                "monthly_boundary_triggered": False,
                "drift_band_triggered": False,
                "history_sessions": n_sessions,
                "history_return_obs": n_return_obs,
            },
        )

    prior_vec = np.array(DEFAULT_WARMUP_PRIOR, dtype=np.float64)
    if warmup_prior is not None:
        canon_p = _canonicalize_sleeve_map(warmup_prior)
        if all(k in canon_p for k in SLEEVE_KEYS):
            p_arr = np.array([canon_p[k] for k in SLEEVE_KEYS], dtype=np.float64)
            if float(np.sum(p_arr)) > 1e-12:
                prior_vec = p_arr / float(np.sum(p_arr))

    used_warmup = False
    base_weights_diag: dict[str, float] = {}
    after_slack_diag: dict[str, float] = {}
    slack_5d_diag: dict[str, float] = {}
    cum_ret_126d_diag: dict[str, float] = {}
    ann_vols_diag: dict[str, float] = {}
    raw_ann_vols_diag: dict[str, float] = {}
    mean_slack_126d_diag: dict[str, float] = {}
    invested_frac_126d_diag: dict[str, float] = {}

    if n_return_obs < warmup:
        used_warmup = True
        w_target = prior_vec.copy()
        shy_target = 0.0
    else:
        cov = build_annualized_lw_cov(
            effective_rets,
            lookback=lookback,
            overlap_k=overlap_k,
            vol_floor=vol_floor,
        )
        vols_diag = np.sqrt(np.maximum(np.diag(cov), 1e-12))
        ann_vols_diag = {k: round(float(vols_diag[i]), 6) for i, k in enumerate(SLEEVE_KEYS)}

        if mode == "active_risk_hrp":
            raw_ann_vols_diag = dict(ann_vols_diag)
            win_s = slacks_all[-lookback:] if slacks_all.shape[0] > lookback else slacks_all
            mean_sl = (
                np.clip(np.mean(win_s, axis=0), 0.0, 1.0)
                if win_s.shape[0] > 0
                else np.zeros(len(SLEEVE_KEYS), dtype=np.float64)
            )
            inv_frac = np.maximum(1.0 - mean_sl, float(active_vol_floor))
            mean_slack_126d_diag = {
                k: round(float(mean_sl[i]), 6) for i, k in enumerate(SLEEVE_KEYS)
            }
            invested_frac_126d_diag = {
                k: round(float(inv_frac[i]), 6) for i, k in enumerate(SLEEVE_KEYS)
            }
            cov_active = build_active_risk_lw_cov(
                effective_rets,
                slacks_all,
                lookback=lookback,
                overlap_k=overlap_k,
                vol_floor=vol_floor,
                active_vol_floor=active_vol_floor,
            )
            act_vols_diag = np.sqrt(np.maximum(np.diag(cov_active), 1e-12))
            ann_vols_diag = {
                k: round(float(act_vols_diag[i]), 6) for i, k in enumerate(SLEEVE_KEYS)
            }
            w_base = solve_hrp(cov_active, min_w=min_w, max_w=max_w)
            base_weights_diag = {k: round(float(w_base[i]), 6) for i, k in enumerate(SLEEVE_KEYS)}
            w_target = w_base
            shy_target = 0.0
        elif mode == "minvar_lw":
            w_base = solve_minvar_lw(cov, min_w=min_w, max_w=max_w)
            base_weights_diag = {k: round(float(w_base[i]), 6) for i, k in enumerate(SLEEVE_KEYS)}
            w_target = w_base
            shy_target = 0.0
        else:
            w_hrp = solve_hrp(cov, min_w=min_w, max_w=max_w)
            base_weights_diag = {k: round(float(w_hrp[i]), 6) for i, k in enumerate(SLEEVE_KEYS)}

            sl_win = slacks_all[-slack_window:] if slacks_all.shape[0] >= 1 else np.zeros((1, 4))
            slack_5d = np.mean(sl_win, axis=0)
            slack_5d_diag = {k: round(float(slack_5d[i]), 6) for i, k in enumerate(SLEEVE_KEYS)}

            w_slack = apply_excess_slack_recycling(
                w_hrp,
                slack_5d,
                thresh=excess_slack_thresh,
                strength=excess_slack_strength,
                min_w=min_w,
                max_w=max_w,
            )
            after_slack_diag = {k: round(float(w_slack[i]), 6) for i, k in enumerate(SLEEVE_KEYS)}

            if n_return_obs >= rattray_lookback:
                win_tr = effective_rets[-rattray_lookback:]
                cum_126 = np.prod(1.0 + win_tr, axis=0) - 1.0
                cum_ret_126d_diag = {
                    k: round(float(cum_126[i]), 6) for i, k in enumerate(SLEEVE_KEYS)
                }
                w_target, shy_target = apply_rattray_negative_trend_damp(
                    w_slack,
                    cum_126,
                    max_damp=rattray_max_damp,
                    min_w=min_w,
                    max_w=max_w,
                )
            else:
                w_target = w_slack
                shy_target = 0.0

    # Clamp & normalize cleanly
    w_target = np.clip(w_target, 0.0, 1.0)
    gross_risky = float(np.sum(w_target))
    if gross_risky > 1.0:
        w_target /= gross_risky
        shy_target = 0.0
    else:
        shy_target = max(0.0, 1.0 - gross_risky)

    # Drift-band gate against previous live allocation
    max_drift = 1.0
    drift_triggered = True
    if prev_state is not None:
        if current_portfolio_sleeve_weights is not None:
            canon_cur = _canonicalize_sleeve_map(current_portfolio_sleeve_weights)
            cur_shy = float(current_portfolio_sleeve_weights.get("shy_overflow", 0.0))
            cur_5 = np.array(
                [canon_cur.get(k, float(prev_state.current_weights[k])) for k in SLEEVE_KEYS]
                + [cur_shy],
                dtype=np.float64,
            )
            cur_sum = float(np.sum(cur_5))
            if cur_sum > 1e-12:
                cur_5 /= cur_sum
        else:
            cur_5 = np.array(
                [float(prev_state.current_weights[k]) for k in SLEEVE_KEYS]
                + [float(prev_state.shy_overflow_weight)],
                dtype=np.float64,
            )
        tgt_5 = np.append(w_target, shy_target)
        max_drift = float(np.max(np.abs(tgt_5 - cur_5)))
        drift_triggered = max_drift >= drift_band

    asof_iso = asof_date.isoformat()
    next_prior_state: dict[str, Any] | None
    if prev_state is None:
        next_prior_state = None
    elif prev_state.last_eval_asof != asof_iso:
        next_prior_state = prev_state.to_shallow_dict()
    else:
        next_prior_state = (
            {str(k): v for k, v in prev_state.prior_state.items() if str(k) != "prior_state"}
            if prev_state.prior_state is not None
            else None
        )

    extra_active_diag: dict[str, Any] = (
        {
            "active_vol_floor": float(active_vol_floor),
            "raw_ann_vols": raw_ann_vols_diag,
            "mean_slack_126d": mean_slack_126d_diag,
            "invested_frac_126d": invested_frac_126d_diag,
        }
        if mode == "active_risk_hrp"
        else {}
    )

    if prev_state is not None and not drift_triggered:
        updated_state = AllocationState(
            current_weights=dict(prev_state.current_weights),
            shy_overflow_weight=prev_state.shy_overflow_weight,
            last_eval_month=asof_ym,
            last_eval_asof=asof_iso,
            last_rebalance_asof=prev_state.last_rebalance_asof,
            allocator_mode=mode,
            prior_state=next_prior_state,
        )
        return AllocationDecision(
            sleeve_weights=dict(prev_state.current_weights),
            shy_overflow_weight=prev_state.shy_overflow_weight,
            updated_state=updated_state,
            diagnostics={
                "asof_date": asof_iso,
                "eval_month": asof_ym,
                "mode": mode,
                "action": "RETAINED_DRIFT_BAND",
                "monthly_boundary_triggered": True,
                "drift_band_triggered": False,
                "max_drift": round(max_drift, 6),
                "drift_band": drift_band,
                "used_warmup_prior": used_warmup,
                "proposed_target_weights": {
                    k: round(float(w_target[i]), 6) for i, k in enumerate(SLEEVE_KEYS)
                },
                "proposed_shy_overflow": round(shy_target, 6),
                "ann_vols": ann_vols_diag,
                "base_weights": base_weights_diag,
                "after_slack_weights": after_slack_diag,
                "slack_5d": slack_5d_diag,
                "cum_ret_126d": cum_ret_126d_diag,
                **extra_active_diag,
                "history_sessions": n_sessions,
                "history_return_obs": n_return_obs,
            },
        )

    quant_sleeves, quant_shy = _quantize_allocation(w_target.tolist(), shy_target)
    updated_state = AllocationState(
        current_weights=quant_sleeves,
        shy_overflow_weight=quant_shy,
        last_eval_month=asof_ym,
        last_eval_asof=asof_iso,
        last_rebalance_asof=asof_iso,
        allocator_mode=mode,
        prior_state=next_prior_state,
    )
    action = "INITIALIZED" if prev_state is None else "REBALANCED"
    return AllocationDecision(
        sleeve_weights=quant_sleeves,
        shy_overflow_weight=quant_shy,
        updated_state=updated_state,
        diagnostics={
            "asof_date": asof_iso,
            "eval_month": asof_ym,
            "mode": mode,
            "action": action,
            "monthly_boundary_triggered": True,
            "drift_band_triggered": True,
            "max_drift": round(max_drift, 6) if prev_state is not None else None,
            "drift_band": drift_band,
            "used_warmup_prior": used_warmup,
            "ann_vols": ann_vols_diag,
            "base_weights": base_weights_diag,
            "after_slack_weights": after_slack_diag,
            "slack_5d": slack_5d_diag,
            "cum_ret_126d": cum_ret_126d_diag,
            **extra_active_diag,
            "history_sessions": n_sessions,
            "history_return_obs": n_return_obs,
        },
    )


# ---------------------------------------------------------------------------
# 4. Standalone Causal Sleeve Mark-to-Market Simulator & Cache Bootstrap
# ---------------------------------------------------------------------------


def _call_with_supported_kwargs(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn` passing only keyword arguments accepted by its signature."""
    sig = inspect.signature(fn)
    accepts_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_var_kw:
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return fn(*args, **filtered)


def _simulate_single_market_sleeve(
    sessions: Sequence[date],
    start_idx: int,
    week_ends: frozenset[date],
    price_map: Mapping[str, Mapping[date, tuple[float, float]]],
    def_symbol: str,
    oneway_cost: float,
    eval_fn: Callable[[date, dict[str, float], bool], tuple[dict[str, Decimal], dict[str, Any]]],
    *,
    init_nav: float = 1.0,
    init_weights: Mapping[str, float] | None = None,
    init_cash: float | None = None,
) -> tuple[dict[date, float], dict[date, float], dict[str, Any]]:
    """Simulate a single sleeve causally (week-end decision -> next open fill, daily MTM)."""
    nav = float(init_nav)
    pos_val: dict[str, float] = {}
    if init_weights:
        for sym, w in init_weights.items():
            if w > 0.0:
                pos_val[sym] = nav * float(w)
        cash_val = (
            nav * float(init_cash)
            if init_cash is not None
            else max(0.0, nav - sum(pos_val.values()))
        )
    else:
        cash_val = nav

    pending_targets: dict[str, float] | None = None
    is_cold = not bool(init_weights)
    nav_by_date: dict[date, float] = {}
    slack_by_date: dict[date, float] = {}

    for i in range(start_idx, len(sessions)):
        d = sessions[i]
        prev_d = sessions[i - 1] if i > 0 else None

        if pending_targets is not None:
            # Mark existing positions from prev_close -> today open
            if prev_d is not None and pos_val:
                for sym in list(pos_val):
                    cur_px = price_map.get(sym, {}).get(d)
                    prv_px = price_map.get(sym, {}).get(prev_d)
                    if cur_px is not None and prv_px is not None and prv_px[1] > 0.0:
                        pos_val[sym] *= cur_px[0] / prv_px[1]
            eq_open = cash_val + sum(pos_val.values())
            if eq_open > 0.0:
                w_old = {s: v / eq_open for s, v in pos_val.items() if v > 0.0}
                w_new = {
                    s: float(w) for s, w in pending_targets.items() if float(w) > 0.0 and s in price_map and d in price_map[s]
                }
                tot_new = sum(w_new.values())
                if tot_new > 1.0:
                    w_new = {s: w / tot_new for s, w in w_new.items()}
                    tot_new = 1.0
                turnover = sum(
                    abs(w_new.get(s, 0.0) - w_old.get(s, 0.0)) for s in set(w_old) | set(w_new)
                )
                eq_after_cost = eq_open * max(0.0, 1.0 - turnover * oneway_cost)
                pos_val = {s: eq_after_cost * w for s, w in w_new.items()}
                cash_val = max(0.0, eq_after_cost - sum(pos_val.values()))
            # Mark new positions from today open -> today close
            for sym in list(pos_val):
                cur_px = price_map.get(sym, {}).get(d)
                if cur_px is not None and cur_px[0] > 0.0:
                    pos_val[sym] *= cur_px[1] / cur_px[0]
            pending_targets = None
        else:
            # Non-rebalance day: mark existing positions prev_close -> today close
            if prev_d is not None and pos_val:
                for sym in list(pos_val):
                    cur_px = price_map.get(sym, {}).get(d)
                    prv_px = price_map.get(sym, {}).get(prev_d)
                    if cur_px is not None and prv_px is not None and prv_px[1] > 0.0:
                        pos_val[sym] *= cur_px[1] / prv_px[1]

        nav = cash_val + sum(pos_val.values())
        nav_by_date[d] = nav
        def_val = cash_val + pos_val.get(def_symbol, 0.0)
        slack_by_date[d] = min(1.0, max(0.0, def_val / nav)) if nav > 0.0 else 1.0

        # Schedule next-open rebalance on week-end close (or initial cold-start session)
        if d in week_ends or (i == start_idx and is_cold):
            actual_w = {s: v / nav for s, v in pos_val.items() if nav > 0.0 and v > 0.0}
            try:
                tgt_dec, _ = eval_fn(d, actual_w, is_cold)
                pending_targets = {s: float(w) for s, w in tgt_dec.items() if w > 0}
                is_cold = False
            except ValueError as exc:
                raise ValueError(f"Sleeve replay evaluation failed on {d.isoformat()}: {exc}") from exc

    last_d = sessions[-1]
    final_weights = {s: round(v / nav, 8) for s, v in sorted(pos_val.items()) if nav > 0.0 and v > 0.0}
    last_holding = {
        "asof": last_d.isoformat(),
        "nav": round(nav, 8),
        "weights": final_weights,
        "cash": round(max(0.0, cash_val / nav), 8) if nav > 0.0 else 1.0,
    }
    return nav_by_date, slack_by_date, last_holding


def _build_us_price_map(
    eod_by_symbol: Mapping[str, Sequence[UsBarRecord]],
) -> dict[str, dict[date, tuple[float, float]]]:
    """Build `{sym: {session: (adj_open, adj_close)}}` preserving exact open/close ratio."""
    out: dict[str, dict[date, tuple[float, float]]] = {}
    for sym, bars in eod_by_symbol.items():
        smap: dict[date, tuple[float, float]] = {}
        for b in bars:
            adj_open = (
                b.adj_close * (b.raw_open / b.raw_close)
                if b.raw_close > 0.0 and b.raw_open > 0.0
                else b.adj_close
            )
            smap[b.session] = (adj_open, b.adj_close)
        out[sym] = smap
    return out


def _build_hk_price_map(
    bars_by_sym: Mapping[str, Mapping[date, HkBarRecord]],
) -> dict[str, dict[date, tuple[float, float]]]:
    """Build `{sym: {session: (adj_open, adj_close)}}` from HKEX bar cache."""
    out: dict[str, dict[date, tuple[float, float]]] = {}
    for sym, dmap in bars_by_sym.items():
        out[sym] = {d: (float(b.adj_open), float(b.adj_close)) for d, b in dmap.items()}
    return out


def bootstrap_sleeve_history_from_cache(
    asof_date: date,
    *,
    data_dir: Path = Path("data"),
    us_cache_dir: Path | None = None,
    hk_cache_dir: Path | None = None,
    history_sessions: int = 160,
    us_macro_evaluator: Callable[..., tuple[dict[str, Decimal], dict[str, Any]]] | None = None,
    us_sqm_evaluator: Callable[..., tuple[dict[str, Decimal], dict[str, Any]]] | None = None,
) -> SleeveHistoryStore:
    """Bootstrap strictly causal daily sleeve NAV/return/slack history from local Parquet caches.

    Runs all 4 sleeves (auto-using `compute_us_macro_v4_targets` / `compute_us_sqm_v2_targets`
    when available with safe fallback to v1, plus exact `hk_etf_v2` & `hk_bluechip_v2`) across the
    trailing `history_sessions` union US+HK trading days ending strictly `<= asof_date`.
    """
    eff_us = us_cache_dir or data_dir
    eff_hk = hk_cache_dir or data_dir

    us_asof = latest_completed_session("US", asof_date)
    us_data = load_us_dataset_from_cache(eff_us, max_date=us_asof)
    crypto_rows, _ = load_or_fetch_cryptoracle_btc(eff_us, end_date=us_asof, refresh=False)

    hk_ts = load_hk_tushare_from_cache(eff_hk, max_date=asof_date)
    hk_open_set = frozenset(hk_ts.open_dates)
    hk_asof = latest_completed_session("HK", asof_date, hk_open_dates=hk_open_set)
    hk_sessions = tuple(d for d in hk_ts.open_dates if date(2023, 6, 1) <= d <= hk_asof)
    hk_bars, _ = load_hk_eod_from_cache(eff_hk, hk_sessions=hk_sessions, max_date=hk_asof)
    after_hk = [d for d in hk_ts.open_dates if d > hk_asof]
    hk_next = after_hk[0] if after_hk else next_market_session("HK", hk_asof)

    us_sessions = tuple(b.session for b in us_data.eod_by_symbol["SPY.US"] if b.session <= us_asof)
    us_next = next_market_session("US", us_asof)
    us_week_ends = week_end_sessions(us_sessions, us_next)
    hk_week_ends = week_end_sessions(hk_sessions, hk_next)

    union_all = sorted({*us_sessions, *hk_sessions})
    # Leave extra 10-day initial lead-in so first week-end rebalance takes effect before window
    target_union = union_all[-max(history_sessions, 140) :]
    start_cal_date = target_union[0]
    us_start_idx = next((i for i, d in enumerate(us_sessions) if d >= start_cal_date), 0)
    hk_start_idx = next((i for i, d in enumerate(hk_sessions) if d >= start_cal_date), 0)
    # Respect minimum indicator warmup windows
    us_start_idx = max(us_start_idx, min(252, max(0, len(us_sessions) - 1)))
    hk_start_idx = max(hk_start_idx, min(121, max(0, len(hk_sessions) - 1)))

    us_px = _build_us_price_map(us_data.eod_by_symbol)
    hk_px = _build_hk_price_map(hk_bars)

    # 1. US Macro sleeve evaluator (prefer v4 if present, fallback cleanly to v1)
    us_macro_fn: Callable[..., tuple[dict[str, Decimal], dict[str, Any]]] = (
        us_macro_evaluator
        if us_macro_evaluator is not None
        else getattr(
            _us_macro_mod, "compute_us_macro_v4_targets", _us_macro_mod.compute_us_macro_targets
        )
    )
    us_macro_tranche_state: list[Any] = [None]
    us_macro_prev_regime: list[frozenset[str] | None] = [None]

    def _eval_us_macro(
        d: date, actual_w: dict[str, float], is_cold: bool
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        w_dec, diag = _call_with_supported_kwargs(
            us_macro_fn,
            d,
            us_data.eod_by_symbol,
            crypto_rows,
            actual_sleeve_weights=None if is_cold else actual_w,
            prev_active_regime=us_macro_prev_regime[0],
            tranche_state=us_macro_tranche_state[0],
        )
        if isinstance(diag, Mapping):
            if "tranche_state" in diag:
                us_macro_tranche_state[0] = diag["tranche_state"]
            if "active_regime" in diag:
                us_macro_prev_regime[0] = frozenset(str(x) for x in diag["active_regime"])
        return dict(w_dec), dict(diag)

    # 2. US SQM sleeve evaluator (prefer v2 if present, fallback cleanly to v1)
    us_sqm_fn: Callable[..., tuple[dict[str, Decimal], dict[str, Any]]] = (
        us_sqm_evaluator
        if us_sqm_evaluator is not None
        else getattr(
            _us_sqm_mod, "compute_us_sqm_v2_targets", _us_sqm_mod.compute_us_sqm_targets
        )
    )

    def _eval_us_sqm(
        d: date, actual_w: dict[str, float], is_cold: bool
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        held = frozenset(s for s in US_EQUITY_STOCKS if actual_w.get(s, 0.0) > 0.005)
        w_dec, diag = _call_with_supported_kwargs(
            us_sqm_fn,
            d,
            us_data.eod_by_symbol,
            us_data.fundamentals_rows,
            held_stocks=held,
            actual_sleeve_weights=None if is_cold else actual_w,
        )
        return dict(w_dec), dict(diag)

    # 3 & 4. HK ETF v2 and HK Bluechip v2 fast pre-indexed evaluators
    hk_etf_fast = build_hk_etf_v2_evaluator(
        hk_sessions, hk_next, hk_bars, hk_ts.hk_hold_rows, hk_ts.ggt_rows
    )
    hk_etf_held_dir: list[frozenset[str]] = [frozenset()]

    def _eval_hk_etf(
        d: date, actual_w: dict[str, float], is_cold: bool
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        w_dec, diag = hk_etf_fast(
            d,
            actual_sleeve_weights=None if is_cold else actual_w,
            prev_held_directional=hk_etf_held_dir[0],
            is_cold_start=is_cold,
        )
        if not diag.get("retained_via_drift_band", False):
            hk_etf_held_dir[0] = frozenset(str(x) for x in diag.get("selected", ()))
        return dict(w_dec), dict(diag)

    hk_bc_fast = build_hk_bluechip_v2_evaluator(
        hk_sessions, hk_next, hk_bars, hk_ts.hk_hold_rows, hk_ts.ggt_rows
    )

    def _eval_hk_bc(
        d: date, actual_w: dict[str, float], is_cold: bool
    ) -> tuple[dict[str, Decimal], dict[str, Any]]:
        w_dec, diag = hk_bc_fast(
            d,
            actual_sleeve_weights=None if is_cold else actual_w,
            is_cold_start=is_cold,
        )
        return dict(w_dec), dict(diag)

    us_aw_nav, us_aw_sl, us_aw_hold = _simulate_single_market_sleeve(
        us_sessions,
        us_start_idx,
        us_week_ends,
        us_px,
        US_DEFENSIVE_SYMBOL,
        SLEEVE_ONEWAY_COST["us_macro"],
        _eval_us_macro,
    )
    us_sqm_nav, us_sqm_sl, us_sqm_hold = _simulate_single_market_sleeve(
        us_sessions,
        us_start_idx,
        us_week_ends,
        us_px,
        US_DEFENSIVE_SYMBOL,
        SLEEVE_ONEWAY_COST["us_sqm"],
        _eval_us_sqm,
    )
    hk_etf_nav, hk_etf_sl, hk_etf_hold = _simulate_single_market_sleeve(
        hk_sessions,
        hk_start_idx,
        hk_week_ends,
        hk_px,
        HK_DEFENSIVE_SYMBOL,
        SLEEVE_ONEWAY_COST["hk_etf"],
        _eval_hk_etf,
    )
    hk_bc_nav, hk_bc_sl, hk_bc_hold = _simulate_single_market_sleeve(
        hk_sessions,
        hk_start_idx,
        hk_week_ends,
        hk_px,
        HK_DEFENSIVE_SYMBOL,
        SLEEVE_ONEWAY_COST["hk_bluechip"],
        _eval_hk_bc,
    )

    # Align onto union US+HK trading calendar with forward-fill on market holidays
    nav_maps = {
        "us_macro": us_aw_nav,
        "us_sqm": us_sqm_nav,
        "hk_etf": hk_etf_nav,
        "hk_bluechip": hk_bc_nav,
    }
    sl_maps = {
        "us_macro": us_aw_sl,
        "us_sqm": us_sqm_sl,
        "hk_etf": hk_etf_sl,
        "hk_bluechip": hk_bc_sl,
    }
    common_start = max(min(m) for m in nav_maps.values())
    union_dates = sorted(
        {d for m in nav_maps.values() for d in m if common_start <= d <= asof_date}
    )

    last_nav = {k: nav_maps[k][min(d for d in nav_maps[k] if d >= common_start)] for k in SLEEVE_KEYS}
    last_sl = {k: sl_maps[k][min(d for d in sl_maps[k] if d >= common_start)] for k in SLEEVE_KEYS}
    aligned_nav: dict[str, list[float]] = {k: [] for k in SLEEVE_KEYS}
    aligned_sl: dict[str, list[float]] = {k: [] for k in SLEEVE_KEYS}
    for d in union_dates:
        for k in SLEEVE_KEYS:
            if d in nav_maps[k]:
                last_nav[k] = nav_maps[k][d]
                last_sl[k] = sl_maps[k][d]
            aligned_nav[k].append(last_nav[k])
            aligned_sl[k].append(last_sl[k])

    store = SleeveHistoryStore.from_nav_and_slack(union_dates, aligned_nav, aligned_sl)
    store.last_holdings = {
        "us_macro": us_aw_hold,
        "us_sqm": us_sqm_hold,
        "hk_etf": hk_etf_hold,
        "hk_bluechip": hk_bc_hold,
    }
    store.metadata = {
        "bootstrapped_asof": asof_date.isoformat(),
        "us_macro_fn": getattr(us_macro_fn, "__name__", str(us_macro_fn)),
        "us_sqm_fn": getattr(us_sqm_fn, "__name__", str(us_sqm_fn)),
        "hk_etf_fn": "hk_etf_mm_gp_v2",
        "hk_bluechip_fn": "hk_bc_l1_gp_v2",
    }
    return store


def update_or_bootstrap_sleeve_history(
    asof_date: date,
    *,
    state_path: Path = Path("state/bob1_sleeve_history.json"),
    data_dir: Path = Path("data"),
    us_cache_dir: Path | None = None,
    hk_cache_dir: Path | None = None,
    min_history_sessions: int = 127,
    bootstrap_sessions: int = 160,
    latest_sleeve_targets: Mapping[str, Mapping[str, float | Decimal]] | None = None,
    persist: bool = True,
    us_macro_evaluator: Callable[..., tuple[dict[str, Decimal], dict[str, Any]]] | None = None,
    us_sqm_evaluator: Callable[..., tuple[dict[str, Decimal], dict[str, Any]]] | None = None,
) -> SleeveHistoryStore:
    """Load `state/bob1_sleeve_history.json`, incrementally advance to `asof_date`, or bootstrap.

    - If `state_path` is absent or has fewer than `min_history_sessions` sessions `<= asof_date`,
      bootstraps strictly causally from local US+HK Parquet caches.
    - If `state_path` already covers earlier dates (`last_date < asof_date`), marks each sleeve's
      recorded holdings to market across `(last_date, asof_date]` from local US+HK EOD caches and
      appends the new daily return & defensive-slack records without recomputing history.
    - Optionally records newly computed `latest_sleeve_targets` into `store.last_holdings` for
      marking subsequent sessions.
    """
    eff_us = us_cache_dir or data_dir
    eff_hk = hk_cache_dir or data_dir

    store: SleeveHistoryStore | None = None
    if state_path.exists():
        loaded = SleeveHistoryStore.load(state_path)
        if len(loaded.slice_up_to(asof_date)) >= min_history_sessions or (
            loaded.last_date is not None and loaded.last_date < asof_date and len(loaded.records) >= min_history_sessions
        ):
            store = loaded

    if store is None:
        store = bootstrap_sleeve_history_from_cache(
            asof_date,
            data_dir=data_dir,
            us_cache_dir=eff_us,
            hk_cache_dir=eff_hk,
            history_sessions=bootstrap_sessions,
            us_macro_evaluator=us_macro_evaluator,
            us_sqm_evaluator=us_sqm_evaluator,
        )
    elif store.last_date is not None and store.last_date < asof_date:
        # Incrementally mark-to-market stored sleeve holdings across (last_date, asof_date]
        last_d = store.last_date
        us_asof = latest_completed_session("US", asof_date)
        us_data = load_us_dataset_from_cache(eff_us, max_date=us_asof)
        hk_ts = load_hk_tushare_from_cache(eff_hk, max_date=asof_date)
        hk_open_set = frozenset(hk_ts.open_dates)
        hk_asof = latest_completed_session("HK", asof_date, hk_open_dates=hk_open_set)
        hk_sessions = tuple(d for d in hk_ts.open_dates if date(2023, 6, 1) <= d <= hk_asof)
        hk_bars, _ = load_hk_eod_from_cache(eff_hk, hk_sessions=hk_sessions, max_date=hk_asof)

        us_px = _build_us_price_map(us_data.eod_by_symbol)
        hk_px = _build_hk_price_map(hk_bars)
        us_sess_all = [b.session for b in us_data.eod_by_symbol["SPY.US"] if b.session <= us_asof]
        hk_sess_all = list(hk_sessions)

        new_union = sorted(
            {d for d in (*us_sess_all, *hk_sess_all) if last_d < d <= asof_date}
        )
        if new_union:
            last_rec = store.records[-1]
            # Initialize per-sleeve position values from last_holdings (or flat fallback)
            sleeve_pos: dict[str, dict[str, float]] = {}
            sleeve_cash: dict[str, float] = {}
            sleeve_prev_d: dict[str, date] = {}
            for k in SLEEVE_KEYS:
                hold = store.last_holdings.get(k, {})
                nav0 = float(last_rec.nav[k])
                w_map = hold.get("weights") if isinstance(hold, Mapping) else None
                if isinstance(w_map, Mapping) and w_map:
                    sleeve_pos[k] = {str(s): nav0 * float(w) for s, w in w_map.items() if float(w) > 0.0}
                    sleeve_cash[k] = max(0.0, nav0 - sum(sleeve_pos[k].values()))
                else:
                    sleeve_pos[k] = {}
                    sleeve_cash[k] = nav0
                mkt_sess = us_sess_all if k in ("us_macro", "us_sqm") else hk_sess_all
                prior_mkt = [d for d in mkt_sess if d <= last_d]
                sleeve_prev_d[k] = prior_mkt[-1] if prior_mkt else last_d

            us_set = set(us_sess_all)
            hk_set = set(hk_sess_all)
            prev_nav = dict(last_rec.nav)
            prev_sl = dict(last_rec.defensive_slack)

            for d in new_union:
                nav_d: dict[str, float] = {}
                ret_d: dict[str, float] = {}
                sl_d: dict[str, float] = {}
                for k in SLEEVE_KEYS:
                    is_us = k in ("us_macro", "us_sqm")
                    is_open = d in us_set if is_us else d in hk_set
                    px_map = us_px if is_us else hk_px
                    def_sym = US_DEFENSIVE_SYMBOL if is_us else HK_DEFENSIVE_SYMBOL
                    if is_open:
                        pd = sleeve_prev_d[k]
                        for sym in list(sleeve_pos[k]):
                            cur_px = px_map.get(sym, {}).get(d)
                            prv_px = px_map.get(sym, {}).get(pd)
                            if cur_px is not None and prv_px is not None and prv_px[1] > 0.0:
                                sleeve_pos[k][sym] *= cur_px[1] / prv_px[1]
                        sleeve_prev_d[k] = d
                        cur_nav = sleeve_cash[k] + sum(sleeve_pos[k].values())
                        def_val = sleeve_cash[k] + sleeve_pos[k].get(def_sym, 0.0)
                        cur_sl = min(1.0, max(0.0, def_val / cur_nav)) if cur_nav > 0.0 else 1.0
                    else:
                        cur_nav = prev_nav[k]
                        cur_sl = prev_sl[k]
                    nav_d[k] = cur_nav
                    ret_d[k] = (cur_nav / prev_nav[k] - 1.0) if prev_nav[k] > 0.0 else 0.0
                    sl_d[k] = cur_sl
                store.append_record(
                    SleeveDayRecord(
                        session=d,
                        nav=nav_d,
                        daily_return=ret_d,
                        defensive_slack=sl_d,
                    )
                )
                prev_nav = nav_d
                prev_sl = sl_d

            for k in SLEEVE_KEYS:
                cur_nav = prev_nav[k]
                store.last_holdings[k] = {
                    "asof": asof_date.isoformat(),
                    "nav": round(cur_nav, 8),
                    "weights": {
                        s: round(v / cur_nav, 8)
                        for s, v in sorted(sleeve_pos[k].items())
                        if cur_nav > 0.0 and v > 0.0
                    },
                    "cash": round(max(0.0, sleeve_cash[k] / cur_nav), 8) if cur_nav > 0.0 else 1.0,
                }

    if latest_sleeve_targets is not None and store.records:
        cur_nav_map = store.records[-1].nav
        for raw_k, w_map in latest_sleeve_targets.items():
            canon_k = SLEEVE_ALIASES.get(str(raw_k))
            if canon_k is None:
                continue
            clean_w = {
                str(s): round(float(w), 8) for s, w in sorted(w_map.items()) if float(w) > 0.0
            }
            tot_w = sum(clean_w.values())
            store.last_holdings[canon_k] = {
                "asof": asof_date.isoformat(),
                "nav": round(float(cur_nav_map[canon_k]), 8),
                "weights": clean_w,
                "cash": round(max(0.0, 1.0 - tot_w), 8),
            }

    if persist:
        store.save(state_path)
    return store


__all__ = [
    "ALLOC_STATE_SCHEMA_ID",
    "DEFAULT_ACTIVE_VOL_FLOOR",
    "DEFAULT_WARMUP_PRIOR",
    "HISTORY_SCHEMA_ID",
    "SLEEVE_ALIASES",
    "SLEEVE_KEYS",
    "SLEEVE_ONEWAY_COST",
    "VALID_ALLOCATOR_MODES",
    "AllocationDecision",
    "AllocationState",
    "AllocatorMode",
    "SleeveDayRecord",
    "SleeveHistoryStore",
    "active_risk_hrp",
    "apply_excess_slack_recycling",
    "apply_rattray_negative_trend_damp",
    "bootstrap_sleeve_history_from_cache",
    "build_active_risk_lw_cov",
    "build_annualized_lw_cov",
    "compute_bob1_monthly_allocation",
    "ledoit_wolf_cov",
    "load_allocation_state",
    "minvar_lw",
    "overlap_k_returns",
    "parse_allocator_mode",
    "project_bounded_simplex",
    "save_allocation_state",
    "solve_hrp",
    "solve_minvar_lw",
    "update_or_bootstrap_sleeve_history",
]
