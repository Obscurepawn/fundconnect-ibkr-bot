"""Composite weekly plan generator (`hybrid-c` v1 and BoB #1 HRP-Strategic v2/v4) and immutable JSON serializer."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any, Literal

from ..config import (
    ETF_BOARD_LOTS,
    HK_DEFENSIVE_SYMBOL,
    US_DEFENSIVE_SYMBOL,
    US_EQUITY_STOCKS,
    US_MACRO_ETFS,
    SleeveCadences,
    SleeveWeights,
)
from ..data.calendars import (
    latest_completed_session,
    latest_completed_thursday_cutoff,
    latest_completed_week_end,
    next_market_session,
    resolve_execution_session,
    us_open_in_hkt,
)
from ..data.cryptoracle import load_or_fetch_cryptoracle_btc
from ..data.indexone import (
    load_hk_eod_from_cache,
    load_us_dataset_from_cache,
    refresh_hk_indexone_eod,
    refresh_us_indexone_data,
)
from ..data.tushare import load_hk_tushare_from_cache, refresh_hk_tushare_data
from ..execution.hkex_rules import get_hk_board_lot, to_ibkr_contract_fields
from .hk_bluechip import compute_hk_bluechip_targets, compute_hk_bluechip_v2_targets
from .hk_etf import compute_hk_etf_targets, compute_hk_etf_v2_targets
from .portfolio_alloc import (
    AllocationDecision,
    AllocationState,
    AllocatorMode,
    SleeveDayRecord,
    SleeveHistoryStore,
    bootstrap_sleeve_history_from_cache,
    compute_bob1_monthly_allocation,
    load_allocation_state,
    parse_allocator_mode,
    save_allocation_state,
    update_or_bootstrap_sleeve_history,
)
from .us_macro import compute_us_macro_targets, compute_us_macro_v4_targets
from .us_quality_mom import compute_us_sqm_targets, compute_us_sqm_v2_targets

WEIGHT_QUANT = Decimal("0.00000001")
PLAN_SCHEMA_ID = "fundconnect-ibkr-plan/v1"
_DEFAULT_SLEEVE_WEIGHTS = SleeveWeights()
_DEFAULT_SLEEVE_CADENCES = SleeveCadences.hybrid_c()

V1_SLEEVE_NAMES: Mapping[str, str] = {
    "us_macro": "us_macro_allweather_v1",
    "us_sqm": "us_sector_quality_mom_v1",
    "hk_etf": "hk_etf_southbound_rot_v1",
    "hk_bluechip": "hk_southbound_bluechip_v1",
}
BOB1_SLEEVE_NAMES: Mapping[str, str] = {
    "us_macro": "us_macro_allweather_v4",
    "us_sqm": "us_sector_quality_mom_v2",
    "hk_etf": "hk_etf_southbound_rot_v2",
    "hk_bluechip": "hk_southbound_bluechip_v2",
}
BOB1_RATTRAY_OVERFLOW_KEY = "bob1_rattray_overflow"
BOB1_ALLOCATOR_DIAG_KEY = "bob1_portfolio_allocator"


def _q_weight(val: Decimal) -> Decimal:
    if val <= 0:
        return Decimal(0)
    return val.quantize(WEIGHT_QUANT, rounding=ROUND_DOWN)


def _canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )


def _us_ref_close_on_asof(
    eod_by_symbol: Mapping[str, Any], symbol: str, asof_date: date
) -> Decimal:
    bars = [b for b in eod_by_symbol.get(symbol, ()) if b.session <= asof_date]
    if not bars or bars[-1].session != asof_date:
        raise ValueError(f"{symbol} lacks EOD bar on {asof_date}")
    return Decimal(str(bars[-1].raw_close))


def _hk_ref_close_on_asof(
    hk_bars: Mapping[str, Mapping[date, Any]], symbol: str, asof_date: date
) -> Decimal:
    sym_bars = hk_bars.get(symbol)
    if not sym_bars or asof_date not in sym_bars:
        raise ValueError(f"{symbol} lacks HKEX EOD bar on {asof_date}")
    return Decimal(str(sym_bars[asof_date].raw_close))


def _extract_sleeve_weights_from_plan(plan: WeeklyPlan) -> SleeveWeights | None:
    """Parse `SleeveWeights` from either a `hybrid-c` (v1) or `bob1` (v2/v4) `WeeklyPlan`."""
    sw = plan.sleeve_weights
    if not sw:
        return None
    us_mac = sw.get("us_macro_allweather_v4") or sw.get("us_macro_allweather_v1")
    us_sqm = sw.get("us_sector_quality_mom_v2") or sw.get("us_sector_quality_mom_v1")
    hk_etf = sw.get("hk_etf_southbound_rot_v2") or sw.get("hk_etf_southbound_rot_v1")
    hk_bc = sw.get("hk_southbound_bluechip_v2") or sw.get("hk_southbound_bluechip_v1")
    if not (us_mac and us_sqm and hk_etf and hk_bc):
        return None
    shy_ovf = sw.get("shy_overflow", "0.00")
    try:
        return SleeveWeights(
            us_macro=Decimal(us_mac),
            us_sqm=Decimal(us_sqm),
            hk_etf=Decimal(hk_etf),
            hk_bluechip=Decimal(hk_bc),
            shy_overflow=Decimal(shy_ovf),
        )
    except (ValueError, ArithmeticError):
        return None


@dataclass(frozen=True)
class LiveSleeveState:
    """Optional live account holdings normalized per sleeve for week-to-week hysteresis."""

    us_macro_weights: Mapping[str, float] | None = None
    us_macro_prev_regime: frozenset[str] | None = None
    us_sqm_held_stocks: frozenset[str] = frozenset()
    hk_etf_weights: Mapping[str, float] | None = None
    hk_bluechip_weights: Mapping[str, float] | None = None
    hk_bluechip_prev_regime_scale: float | None = None
    previous_plan: WeeklyPlan | None = None
    us_sqm_weights: Mapping[str, float] | None = None
    us_macro_tranche_state: Mapping[str, Any] | None = None
    hk_etf_prev_held_directional: frozenset[str] | None = None

    @classmethod
    def from_live_portfolio_weights(
        cls,
        portfolio_weights: Mapping[str, float],
        *,
        sleeve_weights: SleeveWeights | None = None,
        previous_plan: WeeklyPlan | None = None,
        us_macro_prev_regime: frozenset[str] | None = None,
        hk_bluechip_prev_regime_scale: float | None = None,
        us_macro_tranche_state: Mapping[str, Any] | None = None,
    ) -> LiveSleeveState:
        """Map live total-portfolio weights back into per-sleeve relative weights.

        Cleanly handles both `hybrid-c` (v1) and `bob1` (v2/v4) plans, dynamically adopting
        `previous_plan.sleeve_weights` when `sleeve_weights` is omitted, attributing shared
        `SHY.US` across `us_macro`, `us_sqm`, and `bob1_rattray_overflow`, and carrying forward
        `us_macro_tranche_state` for Staggered 2W `K=2` tranche alternation.
        """
        eff_sw = (
            sleeve_weights
            if sleeve_weights is not None
            else (
                _extract_sleeve_weights_from_plan(previous_plan)
                if previous_plan is not None
                else None
            )
            or _DEFAULT_SLEEVE_WEIGHTS
        )

        eff_prev_regime = us_macro_prev_regime
        eff_hk_bc_scale = hk_bluechip_prev_regime_scale
        eff_tranche_state = us_macro_tranche_state
        prev_hk_dir: frozenset[str] | None = None

        if previous_plan is not None:
            mac_diag = (
                previous_plan.sleeve_diagnostics.get("us_macro_allweather_v4")
                or previous_plan.sleeve_diagnostics.get("us_macro_allweather_v1")
                or {}
            )
            if isinstance(mac_diag, Mapping):
                if eff_prev_regime is None and "active_regime" in mac_diag:
                    eff_prev_regime = frozenset(str(x) for x in mac_diag["active_regime"])
                if eff_tranche_state is None and isinstance(mac_diag.get("tranche_state"), Mapping):
                    eff_tranche_state = dict(mac_diag["tranche_state"])

            bc_diag = (
                previous_plan.sleeve_diagnostics.get("hk_southbound_bluechip_v2")
                or previous_plan.sleeve_diagnostics.get("hk_southbound_bluechip_v1")
                or {}
            )
            if (
                eff_hk_bc_scale is None
                and isinstance(bc_diag, Mapping)
                and "regime_scale" in bc_diag
            ):
                eff_hk_bc_scale = float(bc_diag["regime_scale"])

            etf_diag = (
                previous_plan.sleeve_diagnostics.get("hk_etf_southbound_rot_v2")
                or previous_plan.sleeve_diagnostics.get("hk_etf_southbound_rot_v1")
                or {}
            )
            if isinstance(etf_diag, Mapping):
                raw_dir = etf_diag.get("held_directional")
                if raw_dir is None:
                    raw_dir = etf_diag.get("selected")
                if isinstance(raw_dir, (list, tuple, set, frozenset)):
                    prev_hk_dir = frozenset(str(x) for x in raw_dir)

        hk_etf_scale = float(eff_sw.hk_etf)
        hk_bc_scale = float(eff_sw.hk_bluechip)
        us_mac_scale = float(eff_sw.us_macro)
        us_sqm_scale = float(eff_sw.us_sqm)

        sqm_held_thresh = min(0.005, 0.01 * us_sqm_scale) if us_sqm_scale > 0 else 0.005
        sqm_held = frozenset(
            s for s in US_EQUITY_STOCKS if portfolio_weights.get(s, 0.0) > sqm_held_thresh
        )

        hk_etf_w = {
            s: portfolio_weights[s] / hk_etf_scale
            for s in ETF_BOARD_LOTS
            if portfolio_weights.get(s, 0.0) > 0.0 and hk_etf_scale > 0
        }
        hk_bc_w = {
            s: portfolio_weights[s] / hk_bc_scale
            for s, w in portfolio_weights.items()
            if s.endswith(".HK") and s not in ETF_BOARD_LOTS and w > 0.0 and hk_bc_scale > 0
        }

        # Shared SHY.US attribution across US Macro, US SQM, and optional Rattray overflow
        live_shy_total = portfolio_weights.get("SHY.US", 0.0)
        mac_shy_port = 0.0
        sqm_shy_port = 0.0
        if live_shy_total > 0.0:
            prev_shy_target = (
                previous_plan.target_map().get("SHY.US") if previous_plan is not None else None
            )
            if prev_shy_target is not None and prev_shy_target.portfolio_weight > 0:
                sc_map = prev_shy_target.sleeve_contributions
                mac_c = float(
                    sc_map.get("us_macro_allweather_v4")
                    or sc_map.get("us_macro_allweather_v1")
                    or "0"
                )
                sqm_c = float(
                    sc_map.get("us_sector_quality_mom_v2")
                    or sc_map.get("us_sector_quality_mom_v1")
                    or "0"
                )
                tot_c = float(prev_shy_target.portfolio_weight)
                if tot_c > 0.0:
                    mac_shy_port = live_shy_total * (mac_c / tot_c)
                    sqm_shy_port = live_shy_total * (sqm_c / tot_c)
            else:
                sqm_eq_port = sum(portfolio_weights.get(s, 0.0) for s in US_EQUITY_STOCKS)
                est_sqm_shy_port = min(
                    live_shy_total, max(0.0, 0.975 * us_sqm_scale - sqm_eq_port)
                )
                sqm_shy_port = est_sqm_shy_port
                mac_shy_port = max(0.0, live_shy_total - est_sqm_shy_port)

        us_mac_w: dict[str, float] | None = None
        if eff_prev_regime is not None and us_mac_scale > 0:
            us_mac_w = {
                s: portfolio_weights.get(s, 0.0) / us_mac_scale
                for s in US_MACRO_ETFS
                if s != "SHY.US" and portfolio_weights.get(s, 0.0) > 0.0
            }
            if mac_shy_port > 0.0:
                us_mac_w["SHY.US"] = min(0.975, mac_shy_port / us_mac_scale)

        us_sqm_w: dict[str, float] = {}
        if us_sqm_scale > 0:
            for s in US_EQUITY_STOCKS:
                pw_s = portfolio_weights.get(s, 0.0)
                if pw_s > 0.0:
                    us_sqm_w[s] = pw_s / us_sqm_scale
            if sqm_shy_port > 0.0:
                us_sqm_w["SHY.US"] = min(0.975, sqm_shy_port / us_sqm_scale)

        return cls(
            us_macro_weights=us_mac_w,
            us_macro_prev_regime=eff_prev_regime,
            us_sqm_held_stocks=sqm_held,
            hk_etf_weights=hk_etf_w or None,
            hk_bluechip_weights=hk_bc_w or None,
            hk_bluechip_prev_regime_scale=eff_hk_bc_scale,
            previous_plan=previous_plan,
            us_sqm_weights=us_sqm_w or None,
            us_macro_tranche_state=eff_tranche_state,
            hk_etf_prev_held_directional=prev_hk_dir if hk_etf_w else None,
        )


@dataclass(frozen=True)
class PlanTarget:
    symbol: str
    ibkr_symbol: str
    market: Literal["US", "HK"]
    exchange: str
    currency: Literal["USD", "HKD"]
    asset_class: Literal["etf", "stock"]
    portfolio_weight: Decimal
    sleeve_contributions: dict[str, str]
    ref_close: Decimal
    lot_size: int
    defensive_fallback: str
    is_defensive_fallback: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "ibkr_symbol": self.ibkr_symbol,
            "market": self.market,
            "exchange": self.exchange,
            "currency": self.currency,
            "asset_class": self.asset_class,
            "portfolio_weight": f"{self.portfolio_weight:.8f}",
            "sleeve_contributions": dict(sorted(self.sleeve_contributions.items())),
            "ref_close": str(self.ref_close),
            "lot_size": self.lot_size,
            "defensive_fallback": self.defensive_fallback,
            "is_defensive_fallback": self.is_defensive_fallback,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> PlanTarget:
        return cls(
            symbol=str(raw["symbol"]),
            ibkr_symbol=str(raw["ibkr_symbol"]),
            market="HK" if str(raw["market"]) == "HK" else "US",
            exchange=str(raw["exchange"]),
            currency="HKD" if str(raw["currency"]) == "HKD" else "USD",
            asset_class="etf" if str(raw["asset_class"]) == "etf" else "stock",
            portfolio_weight=Decimal(str(raw["portfolio_weight"])),
            sleeve_contributions={
                str(k): str(v) for k, v in dict(raw["sleeve_contributions"]).items()
            },
            ref_close=Decimal(str(raw["ref_close"])),
            lot_size=int(raw["lot_size"]),
            defensive_fallback=str(raw["defensive_fallback"]),
            is_defensive_fallback=bool(raw["is_defensive_fallback"]),
        )


@dataclass(frozen=True)
class WeeklyPlan:
    schema_id: str
    generated_at_utc: str
    asof_date: date
    scheduled_monday: date
    us_execution_session: date
    us_deferred_holiday: bool
    us_open_hkt: str
    hk_execution_session: date
    hk_deferred_holiday: bool
    sleeve_weights: dict[str, str]
    defensive_fallbacks: dict[str, str]
    defensive_ref_closes: dict[str, str]
    targets: tuple[PlanTarget, ...]
    sleeve_diagnostics: dict[str, Any]
    provenance_digests: dict[str, str]
    summary: dict[str, str]
    plan_sha256: str = field(default="")

    def targets_for_market(self, market: Literal["US", "HK"]) -> tuple[PlanTarget, ...]:
        return tuple(t for t in self.targets if t.market == market)

    def target_map(self) -> dict[str, PlanTarget]:
        return {t.symbol: t for t in self.targets}

    def to_dict_without_hash(self) -> dict[str, Any]:
        return {
            "schema_id": self.schema_id,
            "generated_at_utc": self.generated_at_utc,
            "asof_date": self.asof_date.isoformat(),
            "scheduled_monday": self.scheduled_monday.isoformat(),
            "us_execution_session": self.us_execution_session.isoformat(),
            "us_deferred_holiday": self.us_deferred_holiday,
            "us_open_hkt": self.us_open_hkt,
            "hk_execution_session": self.hk_execution_session.isoformat(),
            "hk_deferred_holiday": self.hk_deferred_holiday,
            "sleeve_weights": dict(sorted(self.sleeve_weights.items())),
            "defensive_fallbacks": dict(sorted(self.defensive_fallbacks.items())),
            "defensive_ref_closes": dict(sorted(self.defensive_ref_closes.items())),
            "targets": [t.to_dict() for t in self.targets],
            "sleeve_diagnostics": self.sleeve_diagnostics,
            "provenance_digests": dict(sorted(self.provenance_digests.items())),
            "summary": dict(sorted(self.summary.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        base = self.to_dict_without_hash()
        digest = self.plan_sha256 or hashlib.sha256(_canonical_json_bytes(base)).hexdigest()
        return {**base, "plan_sha256": digest}


_DEFAULT_LIVE_STATE = LiveSleeveState()


def _cadence_profile_name(
    cadences: SleeveCadences,
    *,
    strategy_profile: Literal["hybrid-c", "bob1"] = "hybrid-c",
) -> str:
    if strategy_profile == "bob1" and cadences == SleeveCadences.bob1():
        return "bob1_1w_stag2w"
    if cadences == SleeveCadences.hybrid_c():
        return "hybrid_c"
    if cadences == SleeveCadences.uniform_1w():
        return "uniform_1w"
    return (
        f"custom_{cadences.us_macro_weeks}w_{cadences.us_sqm_weeks}w_"
        f"{cadences.hk_etf_weeks}w_{cadences.hk_bluechip_weeks}w"
    )


def _should_freeze_sleeve(
    sleeve_name: str,
    target_asof: date,
    cadence_weeks: int,
    previous_plan: WeeklyPlan | None,
    active_symbols_on_asof: set[str],
    prev_sleeve_weight: Decimal,
) -> tuple[bool, date, dict[str, Decimal]]:
    if cadence_weeks <= 1 or previous_plan is None or prev_sleeve_weight <= 0:
        return False, target_asof, {}

    prev_diag_raw = previous_plan.sleeve_diagnostics.get(sleeve_name)
    prev_diag: Mapping[str, Any] = prev_diag_raw if isinstance(prev_diag_raw, Mapping) else {}
    if "last_evaluated_asof" in prev_diag:
        last_eval_date = date.fromisoformat(str(prev_diag["last_evaluated_asof"]))
    elif "session" in prev_diag:
        last_eval_date = date.fromisoformat(str(prev_diag["session"]))
    else:
        last_eval_date = previous_plan.asof_date

    elapsed = (target_asof - last_eval_date).days
    min_days = 7 * cadence_weeks - 3
    if elapsed >= min_days or elapsed <= 0:
        return False, target_asof, {}

    frozen_weights: dict[str, Decimal] = {}
    for t in previous_plan.targets:
        contrib_str = t.sleeve_contributions.get(sleeve_name)
        if contrib_str is None:
            continue
        sw = _q_weight(Decimal(contrib_str) / prev_sleeve_weight)
        if sw > 0:
            frozen_weights[t.symbol] = sw

    if not frozen_weights or not all(sym in active_symbols_on_asof for sym in frozen_weights):
        return False, target_asof, {}

    return True, last_eval_date, frozen_weights


def _build_frozen_diag(
    prev_diag: Mapping[str, Any],
    *,
    target_asof: date,
    last_eval_date: date,
    cadence_weeks: int,
    sleeve_name: str,
) -> dict[str, Any]:
    frozen_diag = dict(prev_diag)
    if sleeve_name == "hk_southbound_bluechip_v1" or "cold_start" in frozen_diag:
        frozen_diag["cold_start"] = False
    frozen_diag["cadence_weeks"] = cadence_weeks
    frozen_diag["cadence_action"] = "HELD_2W_FREEZE"
    frozen_diag["freeze_asof"] = target_asof.isoformat()
    frozen_diag["last_evaluated_asof"] = last_eval_date.isoformat()
    return frozen_diag


def _eval_or_freeze_sleeve(
    sleeve_name: str,
    *,
    target_asof: date,
    cadence_weeks: int,
    previous_plan: WeeklyPlan | None,
    active_symbols_on_asof: set[str],
    default_sleeve_weight: Decimal,
    compute_fn: Callable[[], tuple[dict[str, Decimal], dict[str, Any]]],
) -> tuple[dict[str, Decimal], dict[str, Any]]:
    prev_sw_map = previous_plan.sleeve_weights if previous_plan is not None else {}
    prev_sleeve_weight = Decimal(prev_sw_map.get(sleeve_name, str(default_sleeve_weight)))
    freeze, last_eval, frozen_weights = _should_freeze_sleeve(
        sleeve_name,
        target_asof,
        cadence_weeks,
        previous_plan,
        active_symbols_on_asof,
        prev_sleeve_weight,
    )
    if freeze and previous_plan is not None:
        prev_diag_raw = previous_plan.sleeve_diagnostics.get(sleeve_name, {})
        prev_diag: Mapping[str, Any] = prev_diag_raw if isinstance(prev_diag_raw, Mapping) else {}
        return frozen_weights, _build_frozen_diag(
            prev_diag,
            target_asof=target_asof,
            last_eval_date=last_eval,
            cadence_weeks=cadence_weeks,
            sleeve_name=sleeve_name,
        )
    weights, diag = compute_fn()
    diag["cadence_weeks"] = cadence_weeks
    diag["cadence_action"] = "EVALUATED"
    diag["last_evaluated_asof"] = target_asof.isoformat()
    return weights, diag


def _resolve_prev_allocation_state(
    target_asof: date,
    *,
    previous_plan: WeeklyPlan | None,
    state_dir: Path | None,
    allocator_mode: AllocatorMode,
) -> AllocationState | None:
    """Resolve strictly older PIT-causal `AllocationState` from `previous_plan` or `state_dir`.

    When `state_dir/bob1_allocation_state.json` was already written on `target_asof` itself
    (same-day re-run with `previous_plan=None`), unwraps `loaded.prior_allocation_state()` so
    re-evaluation reproduces identical weights, `action`, `max_drift`, and `plan_sha256` without
    bypassing the 3% monthly drift band.
    """
    if previous_plan is not None and previous_plan.asof_date < target_asof:
        alloc_diag = previous_plan.sleeve_diagnostics.get(BOB1_ALLOCATOR_DIAG_KEY)
        if isinstance(alloc_diag, Mapping) and isinstance(
            alloc_diag.get("allocation_state"), Mapping
        ):
            try:
                cand = AllocationState.from_dict(alloc_diag["allocation_state"])
            except ValueError:
                cand = None
            if cand is not None and cand.allocator_mode == allocator_mode:
                return cand

    if state_dir is not None:
        alloc_path = state_dir / "bob1_allocation_state.json"
        loaded = load_allocation_state(alloc_path)
        if loaded is not None and loaded.allocator_mode == allocator_mode:
            if loaded.last_eval_asof is None:
                return loaded
            loaded_asof = date.fromisoformat(loaded.last_eval_asof)
            if loaded_asof < target_asof:
                return loaded
            if loaded_asof == target_asof:
                try:
                    prior = loaded.prior_allocation_state()
                except ValueError:
                    return None
                if (
                    prior is not None
                    and prior.allocator_mode == allocator_mode
                    and (
                        prior.last_eval_asof is None
                        or date.fromisoformat(prior.last_eval_asof) < target_asof
                    )
                ):
                    return prior
                return None
    return None


def build_weekly_plan(
    *,
    asof_date: date | None = None,
    refresh_data: bool = False,
    data_dir: Path = Path("data"),
    us_cache_dir: Path | None = None,
    hk_cache_dir: Path | None = None,
    sleeve_weights: SleeveWeights | None = None,
    live_state: LiveSleeveState = _DEFAULT_LIVE_STATE,
    cadences: SleeveCadences | None = None,
    rebalance_day: Literal["monday", "friday"] = "monday",
    previous_plan: WeeklyPlan | None = None,
    generated_at_utc: datetime | None = None,
    strategy_profile: Literal["hybrid-c", "bob1"] = "hybrid-c",
    allocator_mode: AllocatorMode = "hrp_strategic",
    state_dir: Path | None = None,
) -> WeeklyPlan:
    """Compute immutable weekly execution plan across all 4 strategies (`hybrid-c` v1 or `bob1`)."""
    allocator_mode = parse_allocator_mode(allocator_mode)
    eff_us_cache = us_cache_dir or data_dir
    eff_hk_cache = hk_cache_dir or data_dir

    if asof_date is not None:
        target_asof = asof_date
    elif rebalance_day == "friday":
        target_asof = latest_completed_thursday_cutoff(datetime.now(UTC))
    else:
        target_asof = latest_completed_week_end("US", datetime.now(UTC).date())

    us_asof = latest_completed_session("US", target_asof)

    if refresh_data:
        us_data = refresh_us_indexone_data(data_dir, end_date=us_asof)
        crypto_rows, crypto_sha = load_or_fetch_cryptoracle_btc(
            data_dir, end_date=us_asof, refresh=True
        )
        hk_ts = refresh_hk_tushare_data(data_dir, end_date=target_asof)
        hk_open_set = frozenset(hk_ts.open_dates)
        hk_asof = latest_completed_session("HK", target_asof, hk_open_dates=hk_open_set)
        hk_sessions = tuple(d for d in hk_ts.open_dates if date(2023, 6, 1) <= d <= hk_asof)
        hk_bars, hk_eod_sha = refresh_hk_indexone_eod(
            data_dir, hk_sessions=hk_sessions, end_date=hk_asof
        )
    else:
        us_data = load_us_dataset_from_cache(eff_us_cache, max_date=us_asof)
        crypto_rows, crypto_sha = load_or_fetch_cryptoracle_btc(
            eff_us_cache, end_date=us_asof, refresh=False
        )
        hk_ts = load_hk_tushare_from_cache(eff_hk_cache, max_date=target_asof)
        hk_open_set = frozenset(hk_ts.open_dates)
        hk_asof = latest_completed_session("HK", target_asof, hk_open_dates=hk_open_set)
        hk_sessions = tuple(d for d in hk_ts.open_dates if date(2023, 6, 1) <= d <= hk_asof)
        hk_bars, hk_eod_sha = load_hk_eod_from_cache(
            eff_hk_cache, hk_sessions=hk_sessions, max_date=hk_asof
        )

    after_hk = [d for d in hk_ts.open_dates if d > hk_asof]
    hk_next_sess = after_hk[0] if after_hk else next_market_session("HK", hk_asof)

    # Resolve scheduled execution day (Monday or Friday, + automatic holiday deferral per exchange)
    target_weekday = 4 if rebalance_day == "friday" else 0
    days_ahead = (target_weekday - target_asof.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    scheduled_monday = target_asof + timedelta(days=days_ahead)
    us_exec_day, us_deferred = resolve_execution_session("US", scheduled_monday)
    hk_exec_day, hk_deferred = resolve_execution_session(
        "HK", scheduled_monday, hk_open_dates=hk_open_set
    )

    eff_prev_plan = previous_plan if previous_plan is not None else live_state.previous_plan
    active_us_symbols = {
        sym
        for sym, bars in us_data.eod_by_symbol.items()
        if (sub := [b for b in bars if b.session <= us_asof]) and sub[-1].session == us_asof
    }
    active_hk_symbols = {
        sym for sym, sym_bars in hk_bars.items() if sym_bars and hk_asof in sym_bars
    }

    combined_raw: dict[str, Decimal] = {}
    contribs: dict[str, dict[str, str]] = {}
    plan_sleeve_weights: dict[str, str]
    plan_diagnostics: dict[str, Any]

    if strategy_profile == "bob1":
        eff_cadences = cadences if cadences is not None else SleeveCadences.bob1()
        history_store: SleeveHistoryStore | None = None
        alloc_decision: AllocationDecision | None = None

        if sleeve_weights is not None:
            eff_sleeve_weights = sleeve_weights
            allocator_diag: dict[str, Any] = {
                "asof_date": target_asof.isoformat(),
                "eval_month": f"{target_asof.year:04d}-{target_asof.month:02d}",
                "mode": allocator_mode,
                "allocator_mode": allocator_mode,
                "action": "EXPLICIT_OVERRIDE",
                "last_eval_month": f"{target_asof.year:04d}-{target_asof.month:02d}",
                "rebalanced": False,
                "shy_overflow_weight": f"{eff_sleeve_weights.shy_overflow:.8f}",
                "us_target_budget": f"{eff_sleeve_weights.us_total:.8f}",
                "hk_target_budget": f"{eff_sleeve_weights.hk_total:.8f}",
            }
        else:
            if state_dir is not None:
                history_store = update_or_bootstrap_sleeve_history(
                    target_asof,
                    state_path=state_dir / "bob1_sleeve_history.json",
                    data_dir=data_dir,
                    us_cache_dir=eff_us_cache,
                    hk_cache_dir=eff_hk_cache,
                    persist=False,
                )
                # Canonicalize records to on-disk JSON precision so initial bootstrap/advance
                # and same-day disk reload yield bit-for-bit identical allocator weights & SHA-256.
                history_store.records = [
                    SleeveDayRecord.from_dict(r.to_dict()) for r in history_store.records
                ]
            else:
                history_store = bootstrap_sleeve_history_from_cache(
                    target_asof,
                    data_dir=data_dir,
                    us_cache_dir=eff_us_cache,
                    hk_cache_dir=eff_hk_cache,
                )
            prev_alloc_state = _resolve_prev_allocation_state(
                target_asof,
                previous_plan=eff_prev_plan,
                state_dir=state_dir,
                allocator_mode=allocator_mode,
            )
            alloc_decision = compute_bob1_monthly_allocation(
                target_asof,
                history_store,
                prev_alloc_state,
                mode=allocator_mode,
            )
            eff_sleeve_weights = SleeveWeights(
                us_macro=alloc_decision.sleeve_weights["us_macro"],
                us_sqm=alloc_decision.sleeve_weights["us_sqm"],
                hk_etf=alloc_decision.sleeve_weights["hk_etf"],
                hk_bluechip=alloc_decision.sleeve_weights["hk_bluechip"],
                shy_overflow=alloc_decision.shy_overflow_weight,
            )
            allocator_diag = {
                **alloc_decision.diagnostics,
                "allocator_mode": allocator_mode,
                "last_eval_month": alloc_decision.updated_state.last_eval_month,
                "rebalanced": alloc_decision.diagnostics.get("action")
                in ("INITIALIZED", "REBALANCED"),
                "shy_overflow_weight": f"{alloc_decision.shy_overflow_weight:.8f}",
                "us_target_budget": f"{eff_sleeve_weights.us_total:.8f}",
                "hk_target_budget": f"{eff_sleeve_weights.hk_total:.8f}",
                "allocation_state": alloc_decision.updated_state.to_dict(),
            }

        eff_tranche_state = live_state.us_macro_tranche_state
        eff_us_mac_prev_regime = live_state.us_macro_prev_regime
        if eff_prev_plan is not None:
            prev_mac_v4 = eff_prev_plan.sleeve_diagnostics.get("us_macro_allweather_v4")
            if isinstance(prev_mac_v4, Mapping):
                if eff_tranche_state is None and isinstance(
                    prev_mac_v4.get("tranche_state"), Mapping
                ):
                    eff_tranche_state = dict(prev_mac_v4["tranche_state"])
                if (
                    eff_us_mac_prev_regime is None
                    and live_state.us_macro_weights is not None
                    and "active_regime" in prev_mac_v4
                ):
                    eff_us_mac_prev_regime = frozenset(str(x) for x in prev_mac_v4["active_regime"])

        w_us_macro, diag_us_macro = _eval_or_freeze_sleeve(
            "us_macro_allweather_v4",
            target_asof=us_asof,
            cadence_weeks=eff_cadences.us_macro_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_us_symbols,
            default_sleeve_weight=eff_sleeve_weights.us_macro,
            compute_fn=lambda: compute_us_macro_v4_targets(
                us_asof,
                us_data.eod_by_symbol,
                crypto_rows,
                tranche_state=eff_tranche_state,
                actual_sleeve_weights=live_state.us_macro_weights,
                prev_active_regime=eff_us_mac_prev_regime,
            ),
        )
        w_us_sqm, diag_us_sqm = _eval_or_freeze_sleeve(
            "us_sector_quality_mom_v2",
            target_asof=us_asof,
            cadence_weeks=eff_cadences.us_sqm_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_us_symbols,
            default_sleeve_weight=eff_sleeve_weights.us_sqm,
            compute_fn=lambda: compute_us_sqm_v2_targets(
                us_asof,
                us_data.eod_by_symbol,
                us_data.fundamentals_rows,
                held_stocks=live_state.us_sqm_held_stocks,
                actual_sleeve_weights=live_state.us_sqm_weights,
            ),
        )
        w_hk_etf, diag_hk_etf = _eval_or_freeze_sleeve(
            "hk_etf_southbound_rot_v2",
            target_asof=hk_asof,
            cadence_weeks=eff_cadences.hk_etf_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_hk_symbols,
            default_sleeve_weight=eff_sleeve_weights.hk_etf,
            compute_fn=lambda: compute_hk_etf_v2_targets(
                hk_asof,
                hk_sessions,
                hk_next_sess,
                hk_bars,
                hk_ts.hk_hold_rows,
                hk_ts.ggt_rows,
                actual_sleeve_weights=live_state.hk_etf_weights,
                prev_held_directional=live_state.hk_etf_prev_held_directional,
            ),
        )
        w_hk_bc, diag_hk_bc = _eval_or_freeze_sleeve(
            "hk_southbound_bluechip_v2",
            target_asof=hk_asof,
            cadence_weeks=eff_cadences.hk_bluechip_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_hk_symbols,
            default_sleeve_weight=eff_sleeve_weights.hk_bluechip,
            compute_fn=lambda: compute_hk_bluechip_v2_targets(
                hk_asof,
                hk_sessions,
                hk_next_sess,
                hk_bars,
                hk_ts.hk_hold_rows,
                hk_ts.ggt_rows,
                actual_sleeve_weights=live_state.hk_bluechip_weights,
            ),
        )

        # Persist causal sleeve history & monthly allocation state only under explicit `state_dir`
        if state_dir is not None:
            hist_path = state_dir / "bob1_sleeve_history.json"
            existing_hist_last: date | None = None
            if hist_path.exists():
                try:
                    existing_hist_last = SleeveHistoryStore.load(hist_path).last_date
                except (ValueError, KeyError):
                    existing_hist_last = None
            is_live_or_newer = existing_hist_last is None or target_asof >= existing_hist_last

            if (
                is_live_or_newer
                and history_store is not None
                and (history_store.last_date is None or target_asof >= history_store.last_date)
            ):
                if history_store.records:
                    cur_nav_map = history_store.records[-1].nav
                    latest_targets = {
                        "us_macro": w_us_macro,
                        "us_sqm": w_us_sqm,
                        "hk_etf": w_hk_etf,
                        "hk_bluechip": w_hk_bc,
                    }
                    for canon_k, w_map in latest_targets.items():
                        clean_w = {
                            str(s): round(float(w), 8)
                            for s, w in sorted(w_map.items())
                            if float(w) > 0.0
                        }
                        history_store.last_holdings[canon_k] = {
                            "asof": target_asof.isoformat(),
                            "nav": round(float(cur_nav_map[canon_k]), 8),
                            "weights": clean_w,
                            "cash": round(max(0.0, 1.0 - sum(clean_w.values())), 8),
                        }
                history_store.save(hist_path)
            if alloc_decision is not None:
                alloc_state_path = state_dir / "bob1_allocation_state.json"
                existing_alloc = load_allocation_state(alloc_state_path)
                if is_live_or_newer and (
                    existing_alloc is None
                    or existing_alloc.last_eval_asof is None
                    or existing_alloc.last_eval_asof <= target_asof.isoformat()
                ):
                    save_allocation_state(alloc_decision.updated_state, alloc_state_path)

        sleeve_outputs = (
            ("us_macro_allweather_v4", eff_sleeve_weights.us_macro, w_us_macro),
            ("us_sector_quality_mom_v2", eff_sleeve_weights.us_sqm, w_us_sqm),
            ("hk_etf_southbound_rot_v2", eff_sleeve_weights.hk_etf, w_hk_etf),
            ("hk_southbound_bluechip_v2", eff_sleeve_weights.hk_bluechip, w_hk_bc),
        )
        for sleeve_name, s_mult, s_map in sleeve_outputs:
            for sym, sw in sorted(s_map.items()):
                contrib = s_mult * sw
                combined_raw[sym] = combined_raw.get(sym, Decimal(0)) + contrib
                contribs.setdefault(sym, {})[sleeve_name] = f"{_q_weight(contrib):.8f}"

        if eff_sleeve_weights.shy_overflow > Decimal(0):
            ovf_contrib = eff_sleeve_weights.shy_overflow
            combined_raw[US_DEFENSIVE_SYMBOL] = (
                combined_raw.get(US_DEFENSIVE_SYMBOL, Decimal(0)) + ovf_contrib
            )
            contribs.setdefault(US_DEFENSIVE_SYMBOL, {})[BOB1_RATTRAY_OVERFLOW_KEY] = (
                f"{_q_weight(ovf_contrib):.8f}"
            )

        plan_sleeve_weights = {
            "us_macro_allweather_v4": f"{eff_sleeve_weights.us_macro:.8f}",
            "us_sector_quality_mom_v2": f"{eff_sleeve_weights.us_sqm:.8f}",
            "hk_etf_southbound_rot_v2": f"{eff_sleeve_weights.hk_etf:.8f}",
            "hk_southbound_bluechip_v2": f"{eff_sleeve_weights.hk_bluechip:.8f}",
        }
        if eff_sleeve_weights.shy_overflow > Decimal(0):
            plan_sleeve_weights["shy_overflow"] = f"{eff_sleeve_weights.shy_overflow:.8f}"

        plan_diagnostics = {
            "us_macro_allweather_v4": diag_us_macro,
            "us_sector_quality_mom_v2": diag_us_sqm,
            "hk_etf_southbound_rot_v2": diag_hk_etf,
            "hk_southbound_bluechip_v2": diag_hk_bc,
            BOB1_ALLOCATOR_DIAG_KEY: allocator_diag,
        }
    else:
        eff_sleeve_weights = (
            sleeve_weights if sleeve_weights is not None else _DEFAULT_SLEEVE_WEIGHTS
        )
        eff_cadences = cadences if cadences is not None else _DEFAULT_SLEEVE_CADENCES

        # 1. Run 4 v1 sleeve engines (honoring Hybrid C / custom per-sleeve cadences)
        w_us_macro, diag_us_macro = _eval_or_freeze_sleeve(
            "us_macro_allweather_v1",
            target_asof=us_asof,
            cadence_weeks=eff_cadences.us_macro_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_us_symbols,
            default_sleeve_weight=eff_sleeve_weights.us_macro,
            compute_fn=lambda: compute_us_macro_targets(
                us_asof,
                us_data.eod_by_symbol,
                crypto_rows,
                actual_sleeve_weights=live_state.us_macro_weights,
                prev_active_regime=live_state.us_macro_prev_regime,
            ),
        )
        w_us_sqm, diag_us_sqm = _eval_or_freeze_sleeve(
            "us_sector_quality_mom_v1",
            target_asof=us_asof,
            cadence_weeks=eff_cadences.us_sqm_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_us_symbols,
            default_sleeve_weight=eff_sleeve_weights.us_sqm,
            compute_fn=lambda: compute_us_sqm_targets(
                us_asof,
                us_data.eod_by_symbol,
                us_data.fundamentals_rows,
                held_stocks=live_state.us_sqm_held_stocks,
            ),
        )
        w_hk_etf, diag_hk_etf = _eval_or_freeze_sleeve(
            "hk_etf_southbound_rot_v1",
            target_asof=hk_asof,
            cadence_weeks=eff_cadences.hk_etf_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_hk_symbols,
            default_sleeve_weight=eff_sleeve_weights.hk_etf,
            compute_fn=lambda: compute_hk_etf_targets(
                hk_asof,
                hk_sessions,
                hk_next_sess,
                hk_bars,
                hk_ts.hk_hold_rows,
                hk_ts.ggt_rows,
                actual_sleeve_weights=live_state.hk_etf_weights,
            ),
        )
        w_hk_bc, diag_hk_bc = _eval_or_freeze_sleeve(
            "hk_southbound_bluechip_v1",
            target_asof=hk_asof,
            cadence_weeks=eff_cadences.hk_bluechip_weeks,
            previous_plan=eff_prev_plan,
            active_symbols_on_asof=active_hk_symbols,
            default_sleeve_weight=eff_sleeve_weights.hk_bluechip,
            compute_fn=lambda: compute_hk_bluechip_targets(
                hk_asof,
                hk_sessions,
                hk_next_sess,
                hk_bars,
                hk_ts.hk_hold_rows,
                hk_ts.ggt_rows,
                actual_sleeve_weights=live_state.hk_bluechip_weights,
                prev_regime_scale=live_state.hk_bluechip_prev_regime_scale,
            ),
        )

        # 2. Combine with 35% / 35% / 20% / 10% sleeve weights
        sleeve_outputs = (
            ("us_macro_allweather_v1", eff_sleeve_weights.us_macro, w_us_macro),
            ("us_sector_quality_mom_v1", eff_sleeve_weights.us_sqm, w_us_sqm),
            ("hk_etf_southbound_rot_v1", eff_sleeve_weights.hk_etf, w_hk_etf),
            ("hk_southbound_bluechip_v1", eff_sleeve_weights.hk_bluechip, w_hk_bc),
        )
        for sleeve_name, s_mult, s_map in sleeve_outputs:
            for sym, sw in sorted(s_map.items()):
                contrib = s_mult * sw
                combined_raw[sym] = combined_raw.get(sym, Decimal(0)) + contrib
                contribs.setdefault(sym, {})[sleeve_name] = f"{_q_weight(contrib):.8f}"

        plan_sleeve_weights = {
            "us_macro_allweather_v1": f"{eff_sleeve_weights.us_macro:.4f}",
            "us_sector_quality_mom_v1": f"{eff_sleeve_weights.us_sqm:.4f}",
            "hk_etf_southbound_rot_v1": f"{eff_sleeve_weights.hk_etf:.4f}",
            "hk_southbound_bluechip_v1": f"{eff_sleeve_weights.hk_bluechip:.4f}",
        }
        plan_diagnostics = {
            "us_macro_allweather_v1": diag_us_macro,
            "us_sector_quality_mom_v1": diag_us_sqm,
            "hk_etf_southbound_rot_v1": diag_hk_etf,
            "hk_southbound_bluechip_v1": diag_hk_bc,
        }

    targets_list: list[PlanTarget] = []
    for sym in sorted(combined_raw):
        pw = _q_weight(combined_raw[sym])
        if pw <= 0:
            continue
        ibkr_sym, exch, ccy = to_ibkr_contract_fields(sym)
        if ccy == "USD":
            mkt: Literal["US", "HK"] = "US"
            currency_lit: Literal["USD", "HKD"] = "USD"
            lot = 1
            ref_px = _us_ref_close_on_asof(us_data.eod_by_symbol, sym, us_asof)
            is_etf = sym in US_MACRO_ETFS
            fallback = US_DEFENSIVE_SYMBOL
        else:
            mkt = "HK"
            currency_lit = "HKD"
            lot = get_hk_board_lot(sym, hk_basic_lots=hk_ts.board_lots)
            ref_px = _hk_ref_close_on_asof(hk_bars, sym, hk_asof)
            is_etf = sym in ETF_BOARD_LOTS
            fallback = HK_DEFENSIVE_SYMBOL

        targets_list.append(
            PlanTarget(
                symbol=sym,
                ibkr_symbol=ibkr_sym,
                market=mkt,
                exchange=exch,
                currency=currency_lit,
                asset_class="etf" if is_etf else "stock",
                portfolio_weight=pw,
                sleeve_contributions=contribs[sym],
                ref_close=ref_px,
                lot_size=lot,
                defensive_fallback=fallback,
                is_defensive_fallback=(sym in {US_DEFENSIVE_SYMBOL, HK_DEFENSIVE_SYMBOL}),
            )
        )

    us_sum = sum((t.portfolio_weight for t in targets_list if t.market == "US"), Decimal(0))
    hk_sum = sum((t.portfolio_weight for t in targets_list if t.market == "HK"), Decimal(0))
    total_invested = us_sum + hk_sum

    shy_ref = _us_ref_close_on_asof(us_data.eod_by_symbol, US_DEFENSIVE_SYMBOL, us_asof)
    hk_mm_ref = _hk_ref_close_on_asof(hk_bars, HK_DEFENSIVE_SYMBOL, hk_asof)
    gen_ts = (generated_at_utc or datetime.now(UTC)).isoformat()

    if strategy_profile == "bob1":
        plan_summary: dict[str, str] = {
            "strategy_profile": "bob1",
            "allocator_mode": allocator_mode,
            "cadence_profile": _cadence_profile_name(eff_cadences, strategy_profile="bob1"),
            "us_target_budget_weight": f"{eff_sleeve_weights.us_total:.8f}",
            "hk_target_budget_weight": f"{eff_sleeve_weights.hk_total:.8f}",
            "shy_overflow_weight": f"{eff_sleeve_weights.shy_overflow:.8f}",
            "us_invested_weight": f"{us_sum:.8f}",
            "us_cash_buffer_weight": f"{(eff_sleeve_weights.us_total - us_sum):.8f}",
            "hk_invested_weight": f"{hk_sum:.8f}",
            "hk_cash_buffer_weight": f"{(eff_sleeve_weights.hk_total - hk_sum):.8f}",
            "total_invested_weight": f"{total_invested:.8f}",
            "total_cash_buffer_weight": f"{(Decimal('1.00') - total_invested):.8f}",
            "target_instrument_count": str(len(targets_list)),
        }
    else:
        plan_summary = {
            "cadence_profile": _cadence_profile_name(eff_cadences, strategy_profile="hybrid-c"),
            "us_invested_weight": f"{us_sum:.8f}",
            "us_cash_buffer_weight": f"{(eff_sleeve_weights.us_total - us_sum):.8f}",
            "hk_invested_weight": f"{hk_sum:.8f}",
            "hk_cash_buffer_weight": f"{(eff_sleeve_weights.hk_total - hk_sum):.8f}",
            "total_invested_weight": f"{total_invested:.8f}",
            "total_cash_buffer_weight": f"{(Decimal('1.00') - total_invested):.8f}",
            "target_instrument_count": str(len(targets_list)),
        }

    draft = WeeklyPlan(
        schema_id=PLAN_SCHEMA_ID,
        generated_at_utc=gen_ts,
        asof_date=target_asof,
        scheduled_monday=scheduled_monday,
        us_execution_session=us_exec_day,
        us_deferred_holiday=us_deferred,
        us_open_hkt=us_open_in_hkt(us_exec_day).isoformat(),
        hk_execution_session=hk_exec_day,
        hk_deferred_holiday=hk_deferred,
        sleeve_weights=plan_sleeve_weights,
        defensive_fallbacks={"US": US_DEFENSIVE_SYMBOL, "HK": HK_DEFENSIVE_SYMBOL},
        defensive_ref_closes={
            US_DEFENSIVE_SYMBOL: str(shy_ref),
            HK_DEFENSIVE_SYMBOL: str(hk_mm_ref),
        },
        targets=tuple(targets_list),
        sleeve_diagnostics=plan_diagnostics,
        provenance_digests={
            "us_eod_sha256": us_data.eod_sha256,
            "us_fundamentals_sha256": us_data.fundamentals_sha256,
            "btc_cryptoracle_sha256": crypto_sha,
            "hk_eod_sha256": hk_eod_sha,
            **hk_ts.digests,
        },
        summary=plan_summary,
    )
    digest = hashlib.sha256(_canonical_json_bytes(draft.to_dict_without_hash())).hexdigest()
    return WeeklyPlan(**{**draft.__dict__, "plan_sha256": digest})


def save_weekly_plan(plan: WeeklyPlan, out_path: Path) -> Path:
    """Persist immutable hash-stamped `plan_<YYYYMMDD>.json`."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(plan.to_dict(), indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def load_weekly_plan(path: Path) -> WeeklyPlan:
    """Load and cryptographically verify a saved `plan_<YYYYMMDD>.json`."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_id") != PLAN_SCHEMA_ID:
        raise ValueError(f"Unsupported plan schema_id: {raw.get('schema_id')}")
    claimed_sha = str(raw.get("plan_sha256") or "")
    body = {k: v for k, v in raw.items() if k != "plan_sha256"}
    actual_sha = hashlib.sha256(_canonical_json_bytes(body)).hexdigest()
    if claimed_sha != actual_sha:
        raise ValueError(
            f"Plan SHA-256 verification failed for {path}: expected {claimed_sha}, got {actual_sha}"
        )
    return WeeklyPlan(
        schema_id=str(raw["schema_id"]),
        generated_at_utc=str(raw["generated_at_utc"]),
        asof_date=date.fromisoformat(str(raw["asof_date"])),
        scheduled_monday=date.fromisoformat(str(raw["scheduled_monday"])),
        us_execution_session=date.fromisoformat(str(raw["us_execution_session"])),
        us_deferred_holiday=bool(raw["us_deferred_holiday"]),
        us_open_hkt=str(raw["us_open_hkt"]),
        hk_execution_session=date.fromisoformat(str(raw["hk_execution_session"])),
        hk_deferred_holiday=bool(raw["hk_deferred_holiday"]),
        sleeve_weights={str(k): str(v) for k, v in dict(raw["sleeve_weights"]).items()},
        defensive_fallbacks={
            str(k): str(v) for k, v in dict(raw["defensive_fallbacks"]).items()
        },
        defensive_ref_closes={
            str(k): str(v) for k, v in dict(raw["defensive_ref_closes"]).items()
        },
        targets=tuple(PlanTarget.from_dict(item) for item in raw["targets"]),
        sleeve_diagnostics=dict(raw["sleeve_diagnostics"]),
        provenance_digests={
            str(k): str(v) for k, v in dict(raw["provenance_digests"]).items()
        },
        summary={str(k): str(v) for k, v in dict(raw["summary"]).items()},
        plan_sha256=claimed_sha,
    )
