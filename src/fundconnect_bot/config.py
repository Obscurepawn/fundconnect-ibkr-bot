"""Configuration models, universes, sleeve weights, and execution safety thresholds."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
HK_TZ = ZoneInfo("Asia/Hong_Kong")
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

US_DEFENSIVE_SYMBOL = "SHY.US"
HK_DEFENSIVE_SYMBOL = "3053.HK"
BOOTSTRAP_SOURCE_SYMBOL = "SGOV.US"

# ---------------- US Universes (D10: v4 skips KWEB/ASHR when china_cap<=0; see US_MACRO_V4_ACTIVE_ETFS) ----------------
US_MACRO_ETFS: tuple[str, ...] = (
    "QQQ.US",
    "SPY.US",
    "SCHD.US",
    "GLD.US",
    "IEF.US",
    "TLT.US",
    "SHY.US",
    "IBIT.US",
    "KWEB.US",  # Legacy v1 / opt-in v4 only when china_cap > 0.0
    "ASHR.US",  # Legacy v1 / opt-in v4 only when china_cap > 0.0
)

US_SECTOR_GROUPS: Mapping[str, tuple[str, ...]] = {
    "semiconductors": (
        "NVDA.US",
        "AVGO.US",
        "AMD.US",
        "AMAT.US",
        "KLAC.US",
        "QCOM.US",
    ),
    "software_hardware": (
        "AAPL.US",
        "MSFT.US",
        "ORCL.US",
        "CRM.US",
        "ADBE.US",
        "INTU.US",
    ),
    "communication": (
        "GOOGL.US",
        "META.US",
        "NFLX.US",
        "TMUS.US",
        "DIS.US",
        "CMCSA.US",
    ),
    "consumer_discretionary": (
        "AMZN.US",
        "TSLA.US",
        "HD.US",
        "MCD.US",
        "TJX.US",
        "LOW.US",
    ),
    "consumer_staples": (
        "COST.US",
        "WMT.US",
        "PG.US",
        "KO.US",
        "PEP.US",
        "PM.US",
    ),
    "financials": (
        "JPM.US",
        "V.US",
        "MA.US",
        "GS.US",
        "SPGI.US",
        "BLK.US",
    ),
    "healthcare": (
        "LLY.US",
        "UNH.US",
        "ABBV.US",
        "JNJ.US",
        "MRK.US",
        "ISRG.US",
    ),
    "industrials_energy": (
        "CAT.US",
        "HON.US",
        "UNP.US",
        "LMT.US",
        "XOM.US",
        "CVX.US",
    ),
}

US_EQUITY_STOCKS: tuple[str, ...] = tuple(
    sorted(sym for group in US_SECTOR_GROUPS.values() for sym in group)
)
US_SECTOR_BY_SYMBOL: Mapping[str, str] = {
    sym: sector for sector, syms in US_SECTOR_GROUPS.items() for sym in syms
}
ALL_US_SYMBOLS: tuple[str, ...] = tuple(sorted({*US_MACRO_ETFS, *US_EQUITY_STOCKS}))

# ---------------- HKEX Universes ----------------
HK_ETF_UNIVERSE: tuple[str, ...] = (
    "2800.HK",  # Tracker Fund of Hong Kong (HSI)
    "2828.HK",  # Hang Seng Investment HSCEI ETF
    "3033.HK",  # CSOP Hang Seng TECH Index ETF
    "2823.HK",  # iShares FTSE China A50 ETF (HKD counter)
    "3081.HK",  # ValueGold ETF (HKD physical gold)
    "3053.HK",  # CSOP Hong Kong Dollar Money Market ETF
)
HK_EQUITY_ETFS: tuple[str, ...] = ("2800.HK", "2828.HK", "3033.HK", "2823.HK")
HK_GOLD_ETF = "3081.HK"
HK_MONEY_ETF = "3053.HK"
HK_BENCHMARK_ETF = "2800.HK"

ETF_BOARD_LOTS: dict[str, int] = {
    "2800.HK": 500,
    "2828.HK": 200,
    "3033.HK": 200,
    "2823.HK": 100,
    "3081.HK": 100,
    "3053.HK": 1,
}

# Static fallback board lots for the 47 HKD Southbound blue-chip universe (verified from hk_basic).
DEFAULT_HK_STOCK_BOARD_LOTS: dict[str, int] = {
    "0002.HK": 500,
    "0003.HK": 1000,
    "0005.HK": 400,
    "0016.HK": 500,
    "0027.HK": 1000,
    "0066.HK": 500,
    "0175.HK": 1000,
    "0267.HK": 1000,
    "0288.HK": 500,
    "0291.HK": 500,
    "0386.HK": 2000,
    "0388.HK": 100,
    "0669.HK": 100,
    "0688.HK": 500,
    "0700.HK": 100,
    "0762.HK": 2000,
    "0857.HK": 2000,
    "0883.HK": 1000,
    "0939.HK": 1000,
    "0941.HK": 500,
    "0968.HK": 2000,
    "0981.HK": 500,
    "0992.HK": 2000,
    "1024.HK": 100,
    "1088.HK": 500,
    "1093.HK": 2000,
    "1109.HK": 500,
    "1211.HK": 500,
    "1288.HK": 1000,
    "1299.HK": 200,
    "1398.HK": 1000,
    "1810.HK": 200,
    "1898.HK": 2000,
    "2015.HK": 100,
    "2020.HK": 200,
    "2269.HK": 500,
    "2318.HK": 500,
    "2319.HK": 1000,
    "2382.HK": 100,
    "2628.HK": 1000,
    "2899.HK": 2000,
    "3690.HK": 100,
    "3968.HK": 500,
    "3988.HK": 1000,
    "9618.HK": 50,
    "9988.HK": 100,
    "9999.HK": 100,
}

HK_BLUECHIP_UNIVERSE: tuple[str, ...] = tuple(sorted(DEFAULT_HK_STOCK_BOARD_LOTS))
ALL_HK_SYMBOLS: tuple[str, ...] = tuple(sorted({*HK_ETF_UNIVERSE, *HK_BLUECHIP_UNIVERSE}))


@dataclass(frozen=True)
class SleeveWeights:
    """Top-level composite portfolio allocation across the 4 verified sleeves."""

    us_macro: Decimal = Decimal("0.35")
    us_sqm: Decimal = Decimal("0.35")
    hk_etf: Decimal = Decimal("0.20")
    hk_bluechip: Decimal = Decimal("0.10")
    shy_overflow: Decimal = Decimal("0.00")

    def __post_init__(self) -> None:
        vals = (
            self.us_macro,
            self.us_sqm,
            self.hk_etf,
            self.hk_bluechip,
            self.shy_overflow,
        )
        if any(v < 0 for v in vals):
            raise ValueError("Sleeve weights must be non-negative")
        total = sum(vals, Decimal(0))
        if abs(total - Decimal("1.00")) > Decimal("0.0005"):
            raise ValueError(f"Sleeve weights must sum to 1.00 (±0.0005), got {total}")

    @property
    def us_total(self) -> Decimal:
        return self.us_macro + self.us_sqm + self.shy_overflow

    @property
    def hk_total(self) -> Decimal:
        return self.hk_etf + self.hk_bluechip


@dataclass(frozen=True)
class ExecutionPolicyConfig:
    """Gap/news-shock thresholds, spread limits, min notional churn filters, and walk-limit caps."""

    # Minimum trade notional to avoid micro-churn commissions
    min_trade_usd: float = 1_500.0
    min_trade_hkd: float = 12_000.0

    # Buy gap & weekend news-shock classification (gap_pct = (mid - ref_close) / ref_close)
    buy_adverse_gap_min: float = -0.03  # < -3.0% -> SKIP_ADVERSE_GAP_DOWN (falling-knife veto)
    buy_mild_gap_max: float = 0.03      # [-3.0%, +3.0%] -> dynamic resize at live mid
    buy_moderate_gap_max: float = 0.06  # (+3.0%, +6.0%] -> 50% staged entry + 50% defensive
    moderate_stage_ratio: float = 0.50  # > +6.0% -> SKIP_GAP_UP (100% to defensive fallback)

    # Sell gap & anti-panic liquidity guard
    sell_severe_gap_threshold: float = -0.05       # < -5.0% -> 3-slice TWAP / Adaptive exit
    sell_flash_crash_threshold: float = -0.12      # < -12.0% -> protective floor limit & alert
    severe_sell_slices: int = 3

    # Bid-ask spread thresholds (switch to passive mid / Adaptive Patient if exceeded)
    max_spread_bps_us: float = 35.0
    max_spread_bps_hk: float = 60.0

    # Bounded Peg-to-Mid / walk-limit repricing parameters (live Level-1 quotes)
    initial_limit_bps: float = 8.0
    walk_step_bps: float = 6.0
    max_walk_steps: int = 3
    max_slippage_bps: float = 25.0
    poll_interval_sec: float = 2.0

    # Free IBKR 15m delayed-quote (`reqMarketDataType(3|4)`) protective limit parameters
    delayed_initial_limit_bps: float = 25.0
    delayed_walk_step_bps: float = 15.0
    delayed_max_slippage_bps: float = 60.0

    # Zero-margin-interest cash reservation buffers
    us_fee_buffer_bps: float = 15.0   # 1.5 bps commission + safety buffer
    hk_stock_fee_buffer_bps: float = 25.0  # 11 bps stamp/commission + tick rounding safety
    hk_etf_fee_buffer_bps: float = 12.0    # Stamp-duty exempt ETF buffer
    require_settled_hkd: bool = True
    default_usdhkd_rate: float = 7.80

    # Bidirectional USD <-> HKD automated FX rebalancing & settlement safety
    min_fx_rebalance_usd: float = 25_000.0  # IDEALPRO standard sizing deadband to avoid micro-churn
    fx_limit_slippage_hkd: float = 0.0005   # Protective USD.HKD limit offset (+/- 0.0005 HKD)
    require_settled_usd_for_fx: bool = True  # Strictly settled USD for zero 1-day margin interest
    hk_fx_fee_buffer_bps: float = 5.0       # FX commission + limit-rate buffer for HKD -> USD guard


@dataclass(frozen=True)
class IbkrConnectionConfig:
    """IBKR TWS / IB Gateway socket connection settings."""

    host: str = "127.0.0.1"
    port: int = 4002  # 4002 = IB Gateway Paper (4001 Live, 7497 TWS Paper, 7496 TWS Live)
    client_id: int = 26
    account: str = ""
    timeout_sec: float = 15.0
    market_data_type: int = 4  # 1=Live, 2=Frozen, 3=Delayed, 4=Delayed-Frozen (free 15m fallback)

    def __post_init__(self) -> None:
        if self.market_data_type not in (1, 2, 3, 4):
            raise ValueError(
                f"market_data_type must be in (1, 2, 3, 4), got {self.market_data_type}"
            )

    @classmethod
    def from_env(cls) -> IbkrConnectionConfig:
        return cls(
            host=os.environ.get("IBKR_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=int(os.environ.get("IBKR_PORT", "4002").strip() or "4002"),
            client_id=int(os.environ.get("IBKR_CLIENT_ID", "26").strip() or "26"),
            account=os.environ.get("IBKR_ACCOUNT", "").strip(),
            market_data_type=int(
                os.environ.get("IBKR_MARKET_DATA_TYPE", "4").strip() or "4"
            ),
        )


@dataclass(frozen=True)
class SleeveCadences:
    """Per-sleeve evaluation cadence in weeks (Hybrid C default: 2W AW + 1W SQM + 1W HK_ETF + 2W HK_BC)."""

    us_macro_weeks: int = 2
    us_sqm_weeks: int = 1
    hk_etf_weeks: int = 1
    hk_bluechip_weeks: int = 2

    def __post_init__(self) -> None:
        vals = (
            self.us_macro_weeks,
            self.us_sqm_weeks,
            self.hk_etf_weeks,
            self.hk_bluechip_weeks,
        )
        if any(w < 1 for w in vals):
            raise ValueError(f"All sleeve cadence weeks must be >= 1, got {vals}")

    @classmethod
    def uniform_1w(cls) -> SleeveCadences:
        return cls(
            us_macro_weeks=1,
            us_sqm_weeks=1,
            hk_etf_weeks=1,
            hk_bluechip_weeks=1,
        )

    @classmethod
    def hybrid_c(cls) -> SleeveCadences:
        return cls(
            us_macro_weeks=2,
            us_sqm_weeks=1,
            hk_etf_weeks=1,
            hk_bluechip_weeks=2,
        )

    @classmethod
    def bob1(cls) -> SleeveCadences:
        """BoB #1 cadence: 1W across all 4 sleeves (US_AW v4 runs Staggered 2W internally weekly)."""
        return cls(
            us_macro_weeks=1,
            us_sqm_weeks=1,
            hk_etf_weeks=1,
            hk_bluechip_weeks=1,
        )


# Active default `us_macro_v4` ETF universe when `china_cap <= 0.0` (D10: excludes dead China ETFs
# `KWEB.US` and `ASHR.US` while keeping `US_MACRO_ETFS` and `ALL_US_SYMBOLS` backward-compatible
# for legacy `v1`, `refresh_us_indexone_data`, `fake_tws_server.py`, and existing callers).
US_MACRO_V4_ACTIVE_ETFS: tuple[str, ...] = (
    "QQQ.US",
    "SPY.US",
    "SCHD.US",
    "GLD.US",
    "IEF.US",
    "TLT.US",
    "SHY.US",
    "IBIT.US",
)

# Opt-in semiconductor core-split ETFs for `UsMacroV4Config.with_smh_core_split(...)`.
US_MACRO_V4_OPTIONAL_ETFS: tuple[str, ...] = ("SMH.US", "SOXX.US")
