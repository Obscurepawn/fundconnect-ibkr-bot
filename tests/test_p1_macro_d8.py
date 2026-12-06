"""Red/green tests for P1 (`us_macro_v4_smh_core_split`), D8 (causal equity corr + semi vol cap), and D10 (dead China ETF skip)."""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import exchange_calendars as xcals  # type: ignore[import-untyped]
import pytest

from fundconnect_bot.config import (
    ALL_US_SYMBOLS,
    US_EQUITY_STOCKS,
    US_MACRO_ETFS,
    US_MACRO_V4_ACTIVE_ETFS,
    US_MACRO_V4_OPTIONAL_ETFS,
)
from fundconnect_bot.data.calendars import us_close_and_cutoff
from fundconnect_bot.data.cryptoracle import load_or_fetch_cryptoracle_btc
from fundconnect_bot.data.indexone import UsBarRecord, load_us_dataset_from_cache
from fundconnect_bot.strategies.us_macro import (
    UsMacroV4Config,
    _compute_v4_raw_targets_from_scores,
    _extract_v4_scores_at_date,
    compute_us_macro_targets,
    compute_us_macro_v4_daily_curve,
    compute_us_macro_v4_targets,
)

TM_US_CACHE_DIR = Path("/home/obscure/TradeMaster/data/fundconnect_us")
HAS_TM_US_CACHE = (TM_US_CACHE_DIR / "indexone").exists() or (
    TM_US_CACHE_DIR / "us_eod.parquet"
).exists()


def _xnys_sessions(start: date, count: int) -> list[date]:
    cal = xcals.get_calendar("XNYS")
    end_guess = start + timedelta(days=int(count * 1.8) + 30)
    all_sess = [ts.date() for ts in cal.sessions_in_range(start.isoformat(), end_guess.isoformat())]
    assert len(all_sess) >= count
    return all_sess[:count]


def _bars_from_log_returns(
    sessions: Sequence[date],
    log_rets: Sequence[float],
    start_px: float = 100.0,
) -> list[UsBarRecord]:
    assert len(sessions) == len(log_rets)
    bars: list[UsBarRecord] = []
    px = start_px
    for i, (sess, lr) in enumerate(zip(sessions, log_rets, strict=True)):
        if i > 0:
            px *= math.exp(lr)
        open_px = px * math.exp(-0.2 * lr) if i > 0 else px
        bars.append(
            UsBarRecord(
                session=sess,
                raw_open=open_px,
                raw_close=px,
                adj_close=px,
                volume=1_000_000.0,
                raw_high=max(open_px, px),
                adj_high=max(open_px, px),
            )
        )
    return bars


def _make_synthetic_eod(
    n_days: int = 340,
    *,
    seed: int = 42,
    include_semi: bool = True,
    semi_sym: str = "SMH.US",
    semi_start_idx: int = 0,
    schd_start_idx: int = 0,
    semi_qqq_loading: float = 0.89,
    semi_schd_loading: float = 0.62,
    semi_ann_vol: float = 0.44,
    qqq_ann_vol: float = 0.19,
    schd_ann_vol: float = 0.14,
    drift_up: bool = True,
) -> tuple[list[date], dict[str, list[UsBarRecord]]]:
    rng = random.Random(seed)
    sessions = _xnys_sessions(date(2024, 1, 2), n_days)
    inv_sqrt = 1.0 / math.sqrt(252.0)

    z_mkt = [rng.gauss(0.0, 1.0) for _ in range(n_days)]
    z_val = [rng.gauss(0.0, 1.0) for _ in range(n_days)]
    z_semi_idio = [rng.gauss(0.0, 1.0) for _ in range(n_days)]
    z_gld = [rng.gauss(0.0, 1.0) for _ in range(n_days)]
    z_bond = [rng.gauss(0.0, 1.0) for _ in range(n_days)]

    mu_eq = 0.0007 if drift_up else -0.0004
    mu_semi = 0.0010 if drift_up else -0.0006

    r_qqq = [mu_eq + qqq_ann_vol * inv_sqrt * z for z in z_mkt]
    r_spy = [0.0006 + 0.15 * inv_sqrt * (0.92 * zm + 0.39 * zv) for zm, zv in zip(z_mkt, z_val, strict=True)]
    r_schd_all = [
        0.0005 + schd_ann_vol * inv_sqrt * (0.70 * zm + math.sqrt(1.0 - 0.70**2) * zv)
        for zm, zv in zip(z_mkt, z_val, strict=True)
    ]
    r_gld = [0.0004 + 0.13 * inv_sqrt * (0.15 * zm + 0.988 * zg) for zm, zg in zip(z_mkt, z_gld, strict=True)]
    r_ief = [0.0002 + 0.07 * inv_sqrt * (0.25 * zm + 0.968 * zb) for zm, zb in zip(z_mkt, z_bond, strict=True)]
    r_tlt = [0.0002 + 0.14 * inv_sqrt * (0.20 * zm + 0.980 * zb) for zm, zb in zip(z_mkt, z_bond, strict=True)]
    r_shy = [0.00012 + 0.012 * inv_sqrt * rng.gauss(0.0, 1.0) for _ in range(n_days)]
    r_kweb = [0.0008 + 0.32 * inv_sqrt * rng.gauss(0.0, 1.0) for _ in range(n_days)]
    r_ashr = [0.0006 + 0.24 * inv_sqrt * rng.gauss(0.0, 1.0) for _ in range(n_days)]

    eod: dict[str, list[UsBarRecord]] = {
        "QQQ.US": _bars_from_log_returns(sessions, r_qqq, 400.0),
        "SPY.US": _bars_from_log_returns(sessions, r_spy, 470.0),
        "SCHD.US": _bars_from_log_returns(sessions[schd_start_idx:], r_schd_all[schd_start_idx:], 75.0),
        "GLD.US": _bars_from_log_returns(sessions, r_gld, 190.0),
        "IEF.US": _bars_from_log_returns(sessions, r_ief, 95.0),
        "TLT.US": _bars_from_log_returns(sessions, r_tlt, 95.0),
        "SHY.US": _bars_from_log_returns(sessions, r_shy, 82.0),
        "KWEB.US": _bars_from_log_returns(sessions, r_kweb, 28.0),
        "ASHR.US": _bars_from_log_returns(sessions, r_ashr, 25.0),
    }

    if include_semi:
        # Construct factor z_semi targeting correlation semi_qqq_loading with z_mkt
        a = semi_qqq_loading
        # Pick b so corr(z_semi, 0.70*z_mkt + sqrt(0.51)*z_val) ~ semi_schd_loading
        b_raw = (semi_schd_loading - 0.70 * a) / math.sqrt(1.0 - 0.70**2)
        max_b = math.sqrt(max(0.0, 0.99 - a * a))
        b = max(-max_b, min(max_b, b_raw))
        c = math.sqrt(max(0.0, 1.0 - a * a - b * b))
        r_semi_all = [
            mu_semi + semi_ann_vol * inv_sqrt * (a * zm + b * zv + c * zi)
            for zm, zv, zi in zip(z_mkt, z_val, z_semi_idio, strict=True)
        ]
        eod[semi_sym] = _bars_from_log_returns(sessions[semi_start_idx:], r_semi_all[semi_start_idx:], 200.0)

    return sessions, eod


class _TrackingMapping(Mapping[str, Sequence[UsBarRecord]]):
    def __init__(self, inner: Mapping[str, Sequence[UsBarRecord]]) -> None:
        self._inner = inner
        self.accessed: set[str] = set()

    def __getitem__(self, key: str) -> Sequence[UsBarRecord]:
        self.accessed.add(key)
        return self._inner[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._inner)

    def __len__(self) -> int:
        return len(self._inner)


def _exact_pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    return cov / math.sqrt(vx * vy)


def test_config_d10_preserves_legacy_and_defines_v4_constants() -> None:
    assert "KWEB.US" in US_MACRO_ETFS
    assert "ASHR.US" in US_MACRO_ETFS
    assert len(US_MACRO_ETFS) == 10
    assert set(ALL_US_SYMBOLS) == set(US_MACRO_ETFS) | set(US_EQUITY_STOCKS)
    assert "KWEB.US" not in US_MACRO_V4_ACTIVE_ETFS
    assert "ASHR.US" not in US_MACRO_V4_ACTIVE_ETFS
    assert set(US_MACRO_V4_ACTIVE_ETFS) == set(US_MACRO_ETFS) - {"KWEB.US", "ASHR.US"}
    assert US_MACRO_V4_OPTIONAL_ETFS == ("SMH.US", "SOXX.US")


def test_with_smh_core_split_preset_and_validation() -> None:
    default_cfg = UsMacroV4Config()
    assert default_cfg.b_qqq == pytest.approx(1.05)
    assert default_cfg.b_smh == pytest.approx(0.0)
    assert default_cfg.semi_symbol == "SMH.US"
    assert default_cfg.semi_vol_cap == pytest.approx(1.0)
    assert default_cfg.eq_corr_window == 126

    split_smh = UsMacroV4Config.with_smh_core_split()
    assert split_smh.b_qqq == pytest.approx(0.65)
    assert split_smh.b_smh == pytest.approx(0.40)
    assert split_smh.b_qqq + split_smh.b_smh == pytest.approx(default_cfg.b_qqq)
    assert split_smh.semi_symbol == "SMH.US"
    assert split_smh.semi_vol_cap == pytest.approx(1.0)
    assert split_smh.eq_corr_window == 126

    split_soxx = UsMacroV4Config.with_smh_core_split("SOXX.US")
    assert split_soxx.semi_symbol == "SOXX.US"
    assert split_soxx.b_qqq == pytest.approx(0.65)
    assert split_soxx.b_smh == pytest.approx(0.40)

    with pytest.raises(ValueError, match="b_smh"):
        UsMacroV4Config(b_smh=-0.1)
    with pytest.raises(ValueError, match="semi_symbol"):
        UsMacroV4Config(b_smh=0.40, semi_symbol="QQQ.US")
    with pytest.raises(ValueError, match="eq_corr_window"):
        UsMacroV4Config(eq_corr_window=0)


def test_default_config_zero_drift_with_or_without_smh_bars() -> None:
    sessions, eod_with_smh = _make_synthetic_eod(n_days=300, include_semi=True)
    eod_without_smh = {k: v for k, v in eod_with_smh.items() if k != "SMH.US"}
    asof = sessions[-1]

    w1, d1 = compute_us_macro_v4_targets(asof, eod_without_smh, [])
    w2, d2 = compute_us_macro_v4_targets(asof, eod_with_smh, [])
    assert w1 == w2
    assert d1 == d2
    assert "SMH.US" not in w2
    assert d2["eq_corr_126"] == {}

    c1 = compute_us_macro_v4_daily_curve(
        eod_without_smh, [], start_date=sessions[255], end_date=sessions[-1], oneway_cost_bps=2.5
    )
    c2 = compute_us_macro_v4_daily_curve(
        eod_with_smh, [], start_date=sessions[255], end_date=sessions[-1], oneway_cost_bps=2.5
    )
    assert c1["sessions"] == c2["sessions"]
    assert c1["navs"] == c2["navs"]
    assert c1["daily_returns"] == c2["daily_returns"]
    assert c1["defensive_slack"] == c2["defensive_slack"]
    assert c1["final_weights"] == c2["final_weights"]


@pytest.mark.skipif(not HAS_TM_US_CACHE, reason="Frozen TradeMaster US cache not present")
def test_default_config_exact_8dec_parity_on_frozen_cache() -> None:
    asof = date(2026, 11, 13)
    us_data = load_us_dataset_from_cache(TM_US_CACHE_DIR, max_date=asof)
    crypto_rows, _ = load_or_fetch_cryptoracle_btc(TM_US_CACHE_DIR, end_date=asof, refresh=False)
    w_mac, diag_mac = compute_us_macro_v4_targets(asof, us_data.eod_by_symbol, crypto_rows)
    assert w_mac == {
        "IEF.US": Decimal("0.05404593"),
        "SCHD.US": Decimal("0.24261245"),
        "SHY.US": Decimal("0.67834160"),
    }
    assert diag_mac["eq_corr_126"] == {}


def test_eq_corr_warmup_fallback_clipping_and_rolling_window() -> None:
    cfg = UsMacroV4Config.with_smh_core_split()

    # 1. Warm-up (< 30 overlapping log-returns -> 29 bars = 28 returns): fallback 0.85 / 0.65
    sessions, eod_warm = _make_synthetic_eod(n_days=280, semi_start_idx=251)  # 29 bars -> 28 log-rets
    asof = sessions[-1]
    active, scores = _extract_v4_scores_at_date(asof, eod_warm, cfg=cfg)
    assert "SMH.US" in active
    assert scores["eq_corr_126"].get("QQQ.US") is None
    assert scores["eq_corr_126"].get("SCHD.US") is None
    _, diag_warm = compute_us_macro_v4_targets(asof, eod_warm, [], config=cfg)
    assert diag_warm["eq_corr_126"]["QQQ.US"] == pytest.approx(0.85)
    assert diag_warm["eq_corr_126"]["SCHD.US"] == pytest.approx(0.65)
    assert diag_warm["eq_corr_126"]["qqq_fallback"] is True
    assert diag_warm["eq_corr_126"]["schd_fallback"] is True

    # 2. Anti-correlated returns clip at lower bound 0.35
    sessions_c, eod_neg = _make_synthetic_eod(n_days=280, semi_qqq_loading=-0.95, semi_schd_loading=-0.90)
    _, scores_neg = _extract_v4_scores_at_date(sessions_c[-1], eod_neg, cfg=cfg)
    assert scores_neg["eq_corr_126"]["QQQ.US"] == pytest.approx(0.35)
    assert scores_neg["eq_corr_126"]["SCHD.US"] == pytest.approx(0.35)

    # 3. Nearly identical returns clip at upper bound 0.98
    _, eod_hi = _make_synthetic_eod(n_days=280, semi_qqq_loading=0.999)
    _, scores_hi = _extract_v4_scores_at_date(sessions_c[-1], eod_hi, cfg=cfg)
    assert scores_hi["eq_corr_126"]["QQQ.US"] == pytest.approx(0.98)

    # 4. Exact match to trailing 126 log-returns (ignoring regime before -126)
    _, eod_mid = _make_synthetic_eod(n_days=300, seed=99, semi_qqq_loading=0.76, semi_schd_loading=0.58)
    asof_m = sessions_c[0]
    sess_m = [b.session for b in eod_mid["QQQ.US"]]
    asof_m = sess_m[-1]
    _, scores_mid = _extract_v4_scores_at_date(asof_m, eod_mid, cfg=cfg)
    smh_bars = eod_mid["SMH.US"]
    qqq_bars = eod_mid["QQQ.US"]
    schd_bars = eod_mid["SCHD.US"]
    lr_smh = [math.log(smh_bars[i].adj_close / smh_bars[i - 1].adj_close) for i in range(1, len(smh_bars))]
    lr_qqq = [math.log(qqq_bars[i].adj_close / qqq_bars[i - 1].adj_close) for i in range(1, len(qqq_bars))]
    lr_schd = [math.log(schd_bars[i].adj_close / schd_bars[i - 1].adj_close) for i in range(1, len(schd_bars))]
    exp_qqq = max(0.35, min(0.98, _exact_pearson(lr_smh[-126:], lr_qqq[-126:])))
    exp_schd = max(0.35, min(0.98, _exact_pearson(lr_smh[-126:], lr_schd[-126:])))
    assert scores_mid["eq_corr_126"]["QQQ.US"] == pytest.approx(exp_qqq, abs=1e-12)
    assert scores_mid["eq_corr_126"]["SCHD.US"] == pytest.approx(exp_schd, abs=1e-12)


def test_live_vs_replay_exact_parity_with_smh_core_split_across_schd_warmup() -> None:
    # SCHD starts mid-sample so replay crosses missing -> <30 fallback -> >=30 rolling -> 126d window
    sessions, eod = _make_synthetic_eod(n_days=420, seed=123, schd_start_idx=265)
    cfg = UsMacroV4Config.with_smh_core_split()
    start_d = sessions[255]
    end_d = sessions[-1]

    curve = compute_us_macro_v4_daily_curve(
        eod,
        [],
        start_date=start_d,
        end_date=end_d,
        config=cfg,
        oneway_cost_bps=2.5,
        include_weight_history=True,
    )
    rebal_diags = curve["rebal_diagnostics"]
    assert len(rebal_diags) >= 20

    # Verify fallback occurred before SCHD reached 30 returns and transitioned to rolling after
    assert any(rd["eq_corr_126"].get("schd_fallback") is True for rd in rebal_diags)
    assert any(rd["eq_corr_126"].get("schd_fallback") is False for rd in rebal_diags)

    tranche_state: dict[str, object] | None = None
    for rd in rebal_diags:
        sess = date.fromisoformat(rd["session"])
        live_active, live_scores = _extract_v4_scores_at_date(sess, eod, cfg=cfg)
        live_fresh, live_meta = _compute_v4_raw_targets_from_scores(
            live_active, live_scores, (None, None, None, None), cfg
        )
        assert live_meta["eq_corr_126"] == rd["eq_corr_126"]
        assert live_meta["unit_vol"] == rd["unit_vol"]
        assert live_meta["vol_deploy"] == rd["vol_deploy"]
        assert set(live_fresh) == set(rd["fresh_targets"])
        for sym in live_fresh:
            assert live_fresh[sym] == pytest.approx(rd["fresh_targets"][sym], abs=1e-12)

        _, live_diag = compute_us_macro_v4_targets(
            sess, eod, [], tranche_state=tranche_state, config=cfg
        )
        tranche_state = live_diag["tranche_state"]
        assert live_diag["eq_corr_126"] == rd["eq_corr_126"]
        _ = us_close_and_cutoff(sess)


def test_d8_fix_eq_set_semi_vol_cap_and_vol_deploy_vs_naive_bug() -> None:
    def _synthetic_scores(
        *,
        sbc: float,
        smh_vol: float,
        rho_qqq: float,
        rho_schd: float,
        include_qqq: bool = True,
        include_schd: bool = True,
        include_ief: bool = True,
        include_gld: bool = False,
    ) -> tuple[frozenset[str], dict[str, dict[str, float | None]]]:
        names = (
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
        scores: dict[str, dict[str, float | None]] = {n: {} for n in names}
        active = {"SHY.US", "SPY.US", "SMH.US"}
        vols = {"SHY.US": 0.015, "SPY.US": 0.16, "SMH.US": smh_vol}
        if include_qqq:
            active.add("QQQ.US")
            vols["QQQ.US"] = 0.22
        if include_schd:
            active.add("SCHD.US")
            vols["SCHD.US"] = 0.15
        if include_ief:
            active.add("IEF.US")
            vols["IEF.US"] = 0.09
        if include_gld:
            active.add("GLD.US")
            vols["GLD.US"] = 0.14

        for sym, v in vols.items():
            scores["vol_10d"][sym] = v
            scores["vol_20d"][sym] = v
            scores["vol_60d"][sym] = v
            scores["ewm_vol_20"][sym] = v
            scores["ewm_vol_60"][sym] = v
            scores["downside_vol_20"][sym] = v / math.sqrt(2.0)
            scores["downside_vol_60"][sym] = v / math.sqrt(2.0)
            if sym == "SHY.US":
                for k in ("ret_20d", "ret_21d", "ret_63d", "ret_126d", "ret_250d"):
                    scores[k][sym] = 0.0
            else:
                # Scale returns proportionally with vol so all active assets share identical comp_z=1.2
                scores["ret_20d"][sym] = 1.2 * v * math.sqrt(20.0 / 252.0)
                scores["ret_21d"][sym] = 1.2 * v * math.sqrt(21.0 / 252.0)
                scores["ret_63d"][sym] = 1.2 * v * math.sqrt(63.0 / 252.0)
                scores["ret_126d"][sym] = 1.2 * v * math.sqrt(126.0 / 252.0)
                scores["ret_250d"][sym] = 1.2 * v * math.sqrt(250.0 / 252.0)
                for k in (
                    "tsmom_21",
                    "tsmom_63",
                    "tsmom_126",
                    "tsmom_250",
                    "ewmac_8_32",
                    "ewmac_16_64",
                    "ewmac_32_128",
                    "ewmac_64_256",
                ):
                    scores[k][sym] = 1.2
        scores["sbc_corr_63"]["SPY.US"] = sbc
        scores["sbc_corr_126"]["SPY.US"] = sbc
        scores["eq_corr_126"]["QQQ.US"] = rho_qqq
        scores["eq_corr_126"]["SCHD.US"] = rho_schd
        return frozenset(active), scores

    cfg = UsMacroV4Config.with_smh_core_split()

    # 1. SMH must be inside eq_set so corr(SMH, IEF) responds to sbc_corr (NOT fixed 0.15).
    # Set sbc_bond_penalty=0.0 so b_ief stays constant and unit_vol changes strictly via rho(SMH, IEF).
    cfg_pure_rho = UsMacroV4Config(b_qqq=0.65, b_smh=0.40, sbc_bond_penalty=0.0)
    act_lo, sc_lo = _synthetic_scores(
        sbc=0.0, smh_vol=0.42, rho_qqq=0.89, rho_schd=0.65, include_qqq=False, include_schd=False
    )
    act_hi, sc_hi = _synthetic_scores(
        sbc=0.50, smh_vol=0.42, rho_qqq=0.89, rho_schd=0.65, include_qqq=False, include_schd=False
    )
    _, meta_lo = _compute_v4_raw_targets_from_scores(
        act_lo, sc_lo, (None, None, None, None), cfg_pure_rho
    )
    _, meta_hi = _compute_v4_raw_targets_from_scores(
        act_hi, sc_hi, (None, None, None, None), cfg_pure_rho
    )
    assert meta_hi["unit_vol"] > meta_lo["unit_vol"]

    # 2. Uncapped semi_vol_cap=1.0 gives strictly lower SMH weight than clamped vol_cap=0.28 when smh_vol=0.45
    act_eq, sc_eq = _synthetic_scores(
        sbc=0.15,
        smh_vol=0.45,
        rho_qqq=0.89,
        rho_schd=0.65,
        include_ief=False,
        include_gld=False,
    )
    cfg_clamped = UsMacroV4Config(b_qqq=0.65, b_smh=0.40, semi_vol_cap=0.28)
    w_fixed, meta_fixed = _compute_v4_raw_targets_from_scores(
        act_eq, sc_eq, (None, None, None, None), cfg
    )
    w_clamped, meta_clamped = _compute_v4_raw_targets_from_scores(
        act_eq, sc_eq, (None, None, None, None), cfg_clamped
    )
    assert w_fixed["SMH.US"] < w_clamped["SMH.US"]

    # 3. Compare exact fixed ex-ante vol_deploy against old D8 bug (rho(SMH,*)=0.15, vol_cap=0.28)
    # With equities-only active (unit_vol > target_port_vol=0.110), vol ceiling binds strictly < 1.0.
    vols_map = {"QQQ.US": 0.22, "SMH.US": 0.45, "SCHD.US": 0.15}
    w_bug_raw = {
        "QQQ.US": 0.65 / 0.22,
        "SMH.US": 0.40 / 0.28,  # old bug: clamped at vol_cap=0.28
        "SCHD.US": 1.05 / 0.15,
    }
    su = sum(w_bug_raw.values())
    nw = {k: v / su for k, v in w_bug_raw.items()}
    old_eq = {"QQQ.US", "SCHD.US"}
    bug_var = 0.0
    for s1, w1 in nw.items():
        for s2, w2 in nw.items():
            if s1 == s2:
                rho = 1.0
            elif s1 in old_eq and s2 in old_eq:
                rho = 0.70
            else:
                rho = 0.15  # old bug: SMH outside eq_set -> corr(SMH, QQQ)=0.15!
            bug_var += w1 * w2 * vols_map[s1] * vols_map[s2] * rho
    bug_unit_vol = math.sqrt(bug_var)
    bug_vol_deploy = min(1.0, cfg.target_port_vol / bug_unit_vol)
    assert bug_vol_deploy < 1.0
    # Fixing correlation (0.15 -> 0.89/0.65) strictly increases unit_vol & lowers vol_deploy (both clamped and uncapped)
    assert meta_clamped["unit_vol"] > bug_unit_vol
    assert meta_clamped["vol_deploy"] < bug_vol_deploy
    assert meta_fixed["unit_vol"] > bug_unit_vol
    assert meta_fixed["vol_deploy"] < bug_vol_deploy
    # Old bug (rho=0.15, vol_cap=0.28) inflates SMH weight materially (>35% here even at fixed b_smh=0.40)
    naive_smh_w = 0.975 * bug_vol_deploy * nw["SMH.US"]
    assert w_fixed["SMH.US"] < naive_smh_w * 0.75
    # Verify exact uncapped RP ratio between SMH (vol=0.45) and QQQ (vol=0.22)
    assert w_fixed["SMH.US"] / w_fixed["QQQ.US"] == pytest.approx(
        (0.40 / 0.45) / (0.65 / 0.22), rel=1e-9
    )


def test_prefix_invariance_causality_with_smh_core_split() -> None:
    sessions, eod_full = _make_synthetic_eod(n_days=380, seed=77)
    cut_idx = 320
    cut_date = sessions[cut_idx]
    start_date = sessions[255]

    eod_trunc = {
        sym: [b for b in bars if b.session <= cut_date] for sym, bars in eod_full.items()
    }
    # Severely corrupt every bar strictly after cut_date to catch any lookahead
    eod_corrupt: dict[str, list[UsBarRecord]] = {}
    for sym, bars in eod_full.items():
        mutated: list[UsBarRecord] = []
        for b in bars:
            if b.session > cut_date:
                mult = 3.5 if sym == "SMH.US" else 0.25
                mutated.append(
                    UsBarRecord(
                        session=b.session,
                        raw_open=b.raw_open * mult,
                        raw_close=b.raw_close * mult,
                        adj_close=b.adj_close * mult,
                        volume=b.volume * 10.0,
                        raw_high=b.raw_high * mult,
                        adj_high=b.adj_high * mult,
                    )
                )
            else:
                mutated.append(b)
        eod_corrupt[sym] = mutated

    cfg = UsMacroV4Config.with_smh_core_split()
    w_t, d_t = compute_us_macro_v4_targets(cut_date, eod_trunc, [], config=cfg)
    w_c, d_c = compute_us_macro_v4_targets(cut_date, eod_corrupt, [], config=cfg)
    assert w_t == w_c
    assert d_t == d_c

    c_trunc = compute_us_macro_v4_daily_curve(
        eod_trunc, [], start_date=start_date, end_date=cut_date, config=cfg, oneway_cost_bps=2.5
    )
    c_corrupt = compute_us_macro_v4_daily_curve(
        eod_corrupt,
        [],
        start_date=start_date,
        end_date=sessions[-1],
        config=cfg,
        oneway_cost_bps=2.5,
    )
    n_pref = len(c_trunc["sessions"])
    assert c_corrupt["sessions"][:n_pref] == c_trunc["sessions"]
    max_nav_err = max(abs(a - b) for a, b in zip(c_trunc["navs"], c_corrupt["navs"][:n_pref], strict=True))
    max_ret_err = max(
        abs(a - b)
        for a, b in zip(c_trunc["daily_returns"], c_corrupt["daily_returns"][:n_pref], strict=True)
    )
    max_slk_err = max(
        abs(c_trunc["defensive_slack"][s] - c_corrupt["defensive_slack"][s])
        for s in c_trunc["sessions"]
    )
    assert max_nav_err <= 1e-12
    assert max_ret_err <= 1e-12
    assert max_slk_err <= 1e-12


def test_d10_skips_dead_china_etfs_when_china_cap_zero_and_evaluates_when_positive() -> None:
    sessions, eod = _make_synthetic_eod(n_days=280, seed=17)
    asof = sessions[-1]

    # Poison KWEB/ASHR with zero adj_close (would crash math.log if evaluated!)
    eod_poisoned = dict(eod)
    for dead in ("KWEB.US", "ASHR.US"):
        eod_poisoned[dead] = [
            UsBarRecord(session=s, raw_open=0.0, raw_close=0.0, adj_close=0.0, volume=0.0)
            for s in sessions
        ]

    tracked = _TrackingMapping(eod_poisoned)
    active, scores = _extract_v4_scores_at_date(asof, tracked)
    assert "KWEB.US" not in tracked.accessed
    assert "ASHR.US" not in tracked.accessed
    assert "KWEB.US" not in active
    assert "ASHR.US" not in active
    assert "KWEB.US" not in scores["ret_21d"]

    tracked_tgt = _TrackingMapping(eod_poisoned)
    w_poison, _ = compute_us_macro_v4_targets(asof, tracked_tgt, [])
    w_clean, _ = compute_us_macro_v4_targets(asof, eod, [])
    assert w_poison == w_clean
    assert "KWEB.US" not in tracked_tgt.accessed
    assert "ASHR.US" not in tracked_tgt.accessed

    tracked_curve = _TrackingMapping(eod_poisoned)
    c_poison = compute_us_macro_v4_daily_curve(
        tracked_curve, [], start_date=sessions[255], end_date=asof, oneway_cost_bps=2.5
    )
    c_clean = compute_us_macro_v4_daily_curve(
        eod, [], start_date=sessions[255], end_date=asof, oneway_cost_bps=2.5
    )
    assert c_poison["navs"] == c_clean["navs"]
    assert "KWEB.US" not in tracked_curve.accessed
    assert "ASHR.US" not in tracked_curve.accessed

    # When china_cap > 0.0, KWEB/ASHR ARE evaluated
    tracked_pos = _TrackingMapping(eod)
    cfg_china = UsMacroV4Config(china_cap=0.08)
    active_pos, _ = _extract_v4_scores_at_date(asof, tracked_pos, cfg=cfg_china)
    assert "KWEB.US" in tracked_pos.accessed and "ASHR.US" in tracked_pos.accessed
    assert "KWEB.US" in active_pos and "ASHR.US" in active_pos

    # Legacy v1 still evaluates KWEB/ASHR
    tracked_v1 = _TrackingMapping(eod)
    compute_us_macro_targets(asof, tracked_v1, [])
    assert "KWEB.US" in tracked_v1.accessed and "ASHR.US" in tracked_v1.accessed


def test_soxx_transfer_and_five_pillar_water_filling() -> None:
    # SOXX.US opt-in preset parity between live and replay
    sessions, eod_soxx = _make_synthetic_eod(n_days=310, seed=55, semi_sym="SOXX.US")
    cfg_soxx = UsMacroV4Config.with_smh_core_split("SOXX.US")
    curve = compute_us_macro_v4_daily_curve(
        eod_soxx,
        [],
        start_date=sessions[255],
        end_date=sessions[-1],
        config=cfg_soxx,
        oneway_cost_bps=2.5,
        include_weight_history=True,
    )
    last_rd = curve["rebal_diagnostics"][-1]
    assert last_rd["eq_corr_126"]["semi_symbol"] == "SOXX.US"
    live_active, live_scores = _extract_v4_scores_at_date(
        date.fromisoformat(last_rd["session"]), eod_soxx, cfg=cfg_soxx
    )
    assert "SOXX.US" in live_active
    live_fresh, live_meta = _compute_v4_raw_targets_from_scores(
        live_active, live_scores, (None, None, None, None), cfg_soxx
    )
    assert live_meta["eq_corr_126"] == last_rd["eq_corr_126"]
    assert live_fresh == pytest.approx(last_rd["fresh_targets"], abs=1e-12)

    # 5-pillar water-filling: 4 low-cap pillars fill sequentially across iterations, 5th gets remainder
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
    sc: dict[str, dict[str, float | None]] = {n: {} for n in feat_names}
    # Force cascading caps across 4 iterations via graded vols where asset_vol_cap / vol triggers one-by-one
    vols = {
        "SHY.US": 0.01,
        "SPY.US": 0.12,
        "QQQ.US": 0.16,
        "SMH.US": 0.20,
        "SCHD.US": 0.14,
        "GLD.US": 0.12,
        "IEF.US": 0.04,
    }
    for sym, v in vols.items():
        for k in ("vol_10d", "vol_20d", "vol_60d", "ewm_vol_20", "ewm_vol_60"):
            sc[k][sym] = v
        sc["downside_vol_20"][sym] = v * 0.7
        sc["downside_vol_60"][sym] = v * 0.7
        if sym == "SHY.US":
            for k in ("ret_20d", "ret_21d", "ret_63d", "ret_126d", "ret_250d"):
                sc[k][sym] = 0.0
        else:
            for k in ("ret_20d", "ret_21d", "ret_63d", "ret_126d", "ret_250d"):
                sc[k][sym] = 0.10
            for k in (
                "tsmom_21",
                "tsmom_63",
                "tsmom_126",
                "tsmom_250",
                "ewmac_8_32",
                "ewmac_16_64",
                "ewmac_32_128",
                "ewmac_64_256",
            ):
                sc[k][sym] = 2.0
    sc["sbc_corr_63"]["SPY.US"] = 0.0
    sc["sbc_corr_126"]["SPY.US"] = 0.0
    sc["eq_corr_126"]["QQQ.US"] = 0.85
    sc["eq_corr_126"]["SCHD.US"] = 0.65
    cfg_wf = UsMacroV4Config(
        b_qqq=0.65,
        b_smh=0.40,
        b_schd=1.05,
        b_gld=1.15,
        b_ief=0.75,
        target_port_vol=0.50,
        max_single_weight=0.18,
        asset_vol_cap=0.055,
        use_tlt_upgrade=False,
    )
    w_wf, _ = _compute_v4_raw_targets_from_scores(
        frozenset(vols), sc, (None, None, None, None), cfg_wf
    )
    # 5 pillars with max_single_weight=0.18 -> at most 0.90 total core (plus defensive overflow <= 0.975)
    assert all(w_wf.get(s, 0.0) <= 0.18 + 1e-9 for s in ("QQQ.US", "SMH.US", "SCHD.US", "IEF.US"))
    assert sum(w_wf.values()) <= 0.975 + 1e-9
    # Specifically SMH must be populated (not dropped due to early termination of 4-step loop)
    assert w_wf["SMH.US"] > 0.05


def test_long_history_pre_20y_calendar_boundary_without_crypto_rows() -> None:
    """Sessions earlier than exchange_calendars' default 20-year rolling start work when no crypto row applies."""
    cal = xcals.get_calendar("XNYS", start="2004-01-01")
    sessions = [ts.date() for ts in cal.sessions_in_range("2004-12-01", "2007-02-01")]
    n_days = len(sessions)
    _, template = _make_synthetic_eod(n_days=n_days, seed=31)
    eod_old = {
        sym: [
            UsBarRecord(
                session=sessions[i],
                raw_open=b.raw_open,
                raw_close=b.raw_close,
                adj_close=b.adj_close,
                volume=b.volume,
                raw_high=b.raw_high,
                adj_high=b.adj_high,
            )
            for i, b in enumerate(bars)
        ]
        for sym, bars in template.items()
    }
    cfg = UsMacroV4Config.with_smh_core_split()
    start_2006 = next(s for s in sessions if s >= date(2006, 1, 3))
    end_2007 = sessions[-1]
    w_old, diag_old = compute_us_macro_v4_targets(start_2006, eod_old, [], config=cfg)
    assert sum(w_old.values(), Decimal(0)) <= Decimal("0.97500000")
    assert "QQQ.US" in diag_old["eq_corr_126"]
    curve = compute_us_macro_v4_daily_curve(
        eod_old, [], start_date=start_2006, end_date=end_2007, config=cfg, oneway_cost_bps=2.5
    )
    assert curve["sessions"][0] == start_2006.isoformat()
    assert all(math.isfinite(x) for x in curve["navs"])


