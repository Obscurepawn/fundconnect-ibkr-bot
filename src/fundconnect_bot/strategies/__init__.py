"""Standalone weekly strategy engines (`hybrid-c` v1 and BoB #1 v2/v4 with ActiveRisk-HRP / HRP-Strategic)."""

from __future__ import annotations

from .composite import (
    BOB1_ALLOCATOR_DIAG_KEY,
    BOB1_RATTRAY_OVERFLOW_KEY,
    BOB1_SLEEVE_NAMES,
    V1_SLEEVE_NAMES,
    LiveSleeveState,
    PlanTarget,
    WeeklyPlan,
    build_weekly_plan,
    load_weekly_plan,
    save_weekly_plan,
)
from .hk_bluechip import compute_hk_bluechip_targets, compute_hk_bluechip_v2_targets
from .hk_etf import compute_hk_etf_targets, compute_hk_etf_v2_targets
from .portfolio_alloc import (
    AllocationDecision,
    AllocationState,
    AllocatorMode,
    SleeveDayRecord,
    SleeveHistoryStore,
    active_risk_hrp,
    bootstrap_sleeve_history_from_cache,
    build_active_risk_lw_cov,
    compute_bob1_monthly_allocation,
    load_allocation_state,
    parse_allocator_mode,
    save_allocation_state,
    update_or_bootstrap_sleeve_history,
)
from .us_macro import (
    UsMacroV4Config,
    compute_us_macro_targets,
    compute_us_macro_v4_daily_curve,
    compute_us_macro_v4_targets,
)
from .us_quality_mom import (
    UsSqmV2Config,
    compute_us_sqm_targets,
    compute_us_sqm_v2_daily_curve,
    compute_us_sqm_v2_targets,
)

__all__ = [
    "BOB1_ALLOCATOR_DIAG_KEY",
    "BOB1_RATTRAY_OVERFLOW_KEY",
    "BOB1_SLEEVE_NAMES",
    "V1_SLEEVE_NAMES",
    "AllocationDecision",
    "AllocationState",
    "AllocatorMode",
    "LiveSleeveState",
    "PlanTarget",
    "SleeveDayRecord",
    "SleeveHistoryStore",
    "UsMacroV4Config",
    "UsSqmV2Config",
    "WeeklyPlan",
    "active_risk_hrp",
    "bootstrap_sleeve_history_from_cache",
    "build_active_risk_lw_cov",
    "build_weekly_plan",
    "compute_bob1_monthly_allocation",
    "compute_hk_bluechip_targets",
    "compute_hk_bluechip_v2_targets",
    "compute_hk_etf_targets",
    "compute_hk_etf_v2_targets",
    "compute_us_macro_targets",
    "compute_us_macro_v4_daily_curve",
    "compute_us_macro_v4_targets",
    "compute_us_sqm_targets",
    "compute_us_sqm_v2_daily_curve",
    "compute_us_sqm_v2_targets",
    "load_allocation_state",
    "load_weekly_plan",
    "parse_allocator_mode",
    "save_allocation_state",
    "save_weekly_plan",
    "update_or_bootstrap_sleeve_history",
]
