"""CLI entry point (`fundconnect-bot`) for weekly planning, Monday simulation, and IBKR execution."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from .config import (
    BOOTSTRAP_SOURCE_SYMBOL,
    HK_TZ,
    NY_TZ,
    ExecutionPolicyConfig,
    IbkrConnectionConfig,
    SleeveCadences,
    SleeveWeights,
)
from .data.calendars import latest_completed_thursday_cutoff, latest_completed_week_end
from .execution.broker import (
    CashSnap,
    IbAsyncBrokerAdapter,
    MockBrokerAdapter,
    PositionSnap,
    Quote,
)
from .execution.hkex_rules import round_market_price
from .execution.policy import (
    ExecutionReport,
    FxRebalanceReport,
    compute_portfolio_equity_usd,
    execute_fx_rebalance_only,
    execute_market_rebalance,
)
from .strategies.composite import (
    LiveSleeveState,
    WeeklyPlan,
    build_weekly_plan,
    load_weekly_plan,
    save_weekly_plan,
)
from .strategies.portfolio_alloc import parse_allocator_mode

DEFAULT_LOCAL_DATA_DIR = Path("/home/obscure/fundconnect-ibkr-bot/data")
DEFAULT_FALLBACK_US_CACHE = Path("/home/obscure/TradeMaster/data/fundconnect_us")
DEFAULT_FALLBACK_HK_CACHE = Path("/home/obscure/TradeMaster/data/fundconnect_hk")


def load_env_file_defaults(env_paths: Sequence[Path] | None = None) -> dict[str, str]:
    """Populate missing `os.environ` keys from `~/.config/fundconnect-bot/env` and `./.env`."""
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    user_cfg_dir = Path(xdg_cfg).expanduser() if xdg_cfg else (Path.home() / ".config")
    candidates: tuple[Path, ...] = (
        tuple(env_paths)
        if env_paths is not None
        else (user_cfg_dir / "fundconnect-bot" / "env", Path(".env"))
    )
    loaded: dict[str, str] = {}
    for env_path in candidates:
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            raw_key, raw_val = line.split("=", 1)
            key = raw_key.strip()
            if not key:
                continue
            val = raw_val.strip()
            if val and val[0] in ('"', "'"):
                end_idx = val.find(val[0], 1)
                if end_idx != -1:
                    val = val[1:end_idx]
            elif " #" in val:
                val = val.split(" #", 1)[0].rstrip()
            if key not in os.environ:
                os.environ.setdefault(key, val)
                loaded[key] = val
    return loaded


def _resolve_cache_dirs(
    data_dir: Path, us_cache_dir: Path | None, hk_cache_dir: Path | None
) -> tuple[Path, Path]:
    us_sub, hk_sub = data_dir / "us", data_dir / "hk"
    fb_us = DEFAULT_LOCAL_DATA_DIR / "us" if (DEFAULT_LOCAL_DATA_DIR / "us").exists() else DEFAULT_FALLBACK_US_CACHE
    fb_hk = DEFAULT_LOCAL_DATA_DIR / "hk" if (DEFAULT_LOCAL_DATA_DIR / "hk").exists() else DEFAULT_FALLBACK_HK_CACHE
    us_dir = us_cache_dir or (
        us_sub if (us_sub / "indexone").exists() or (us_sub / "prepared").exists() or (us_sub / "us_eod.parquet").exists()
        else (data_dir if (data_dir / "us_eod.parquet").exists() or (data_dir / "indexone").exists() else (fb_us if fb_us.exists() else data_dir))
    )
    hk_dir = hk_cache_dir or (
        hk_sub if (hk_sub / "tushare").exists() or (hk_sub / "hk_eod.parquet").exists()
        else (data_dir if (data_dir / "tushare").exists() else (fb_hk if fb_hk.exists() else data_dir))
    )
    return us_dir, hk_dir


def _synthetic_quote(
    symbol: str,
    ref_close: float,
    *,
    gap_pct: float = 0.0,
    spread_bps: float = 6.0,
) -> Quote:
    mkt: Literal["US", "HK"] = "HK" if symbol.endswith(".HK") else "US"
    mid = ref_close * (1.0 + gap_pct)
    half = mid * (spread_bps / 20_000.0)
    bid_d = round_market_price(max(0.01, mid - half), "BUY", market=mkt, symbol=symbol)
    ask_d = round_market_price(mid + half, "SELL", market=mkt, symbol=symbol)
    if ask_d < bid_d:
        ask_d = bid_d
    return Quote(
        symbol=symbol,
        bid=float(bid_d),
        ask=float(ask_d),
        last=float(0.5 * (float(bid_d) + float(ask_d))),
        prev_close=ref_close,
    )


def _format_plan_markdown(plan: WeeklyPlan) -> str:
    strategy_profile = plan.summary.get("strategy_profile", "hybrid-c")
    cadence_profile = plan.summary.get("cadence_profile", "hybrid_c")

    preferred_weight_order = (
        "us_macro_allweather_v4",
        "us_sector_quality_mom_v2",
        "hk_etf_southbound_rot_v2",
        "hk_southbound_bluechip_v2",
        "shy_overflow",
        "us_macro_allweather_v1",
        "us_sector_quality_mom_v1",
        "hk_etf_southbound_rot_v1",
        "hk_southbound_bluechip_v1",
    )
    ordered_weight_keys = [k for k in preferred_weight_order if k in plan.sleeve_weights] + [
        k for k in sorted(plan.sleeve_weights) if k not in preferred_weight_order
    ]
    weight_parts = [
        f"`{Decimal(plan.sleeve_weights[k]):.2%} {k}`" for k in ordered_weight_keys
    ]
    weight_line = (
        " + ".join(weight_parts)
        if weight_parts
        else "`35.00% us_macro_allweather_v1` + `35.00% us_sector_quality_mom_v1` + `20.00% hk_etf_southbound_rot_v1` + `10.00% hk_southbound_bluechip_v1`"
    )

    cadence_keys = (
        "us_macro_allweather_v4",
        "us_sector_quality_mom_v2",
        "hk_etf_southbound_rot_v2",
        "hk_southbound_bluechip_v2",
        "us_macro_allweather_v1",
        "us_sector_quality_mom_v1",
        "hk_etf_southbound_rot_v1",
        "hk_southbound_bluechip_v1",
    )
    cadence_parts: list[str] = []
    for sleeve_name in cadence_keys:
        s_diag = plan.sleeve_diagnostics.get(sleeve_name)
        if isinstance(s_diag, Mapping) and (
            "cadence_weeks" in s_diag or "cadence_action" in s_diag
        ):
            cw = s_diag.get("cadence_weeks", 1)
            act = s_diag.get("cadence_action", "EVALUATED")
            cadence_parts.append(f"`{sleeve_name}` (`{cw}W` {act})")

    allocator_lines: list[str] = []
    alloc_diag = plan.sleeve_diagnostics.get("bob1_portfolio_allocator")
    if isinstance(alloc_diag, Mapping):
        alloc_mode = str(
            alloc_diag.get("allocator_mode")
            or alloc_diag.get("mode")
            or plan.summary.get("allocator_mode", "active_risk_hrp")
        )
        alloc_action = str(alloc_diag.get("action", "EVALUATED"))
        last_eval_month = str(
            alloc_diag.get("last_eval_month") or alloc_diag.get("eval_month") or "N/A"
        )
        rebalanced_flag = bool(alloc_diag.get("rebalanced", False))
        shy_ovf = Decimal(
            str(
                alloc_diag.get("shy_overflow_weight")
                or plan.summary.get("shy_overflow_weight", "0")
            )
        )
        us_budget = Decimal(
            str(
                alloc_diag.get("us_target_budget")
                or plan.summary.get("us_target_budget_weight", "0")
            )
        )
        hk_budget = Decimal(
            str(
                alloc_diag.get("hk_target_budget")
                or plan.summary.get("hk_target_budget_weight", "0")
            )
        )
        allocator_lines.append(
            f"- **BoB #1 组合配置器 (`{alloc_mode}`)**: action=`{alloc_action}`, "
            f"`last_eval_month={last_eval_month}`, `rebalanced={rebalanced_flag}`, "
            f"`shy_overflow={shy_ovf:.2%}`, US/HK目标配比=`{us_budget:.2%}` / `{hk_budget:.2%}`"
        )

    day_label = "周五" if plan.scheduled_monday.weekday() == 4 else "周一"
    ref_label = "周四参考收盘价" if plan.scheduled_monday.weekday() == 4 else "周五参考收盘价"
    lines = [
        f"# {day_label}自动调仓计划书 (`asof={plan.asof_date.isoformat()}`)",
        "",
        f"- **策略配置 (`strategy_profile`)**: `{strategy_profile}`",
        f"- **计划哈希 (`plan_sha256`)**: `{plan.plan_sha256}`",
        f"- **港股执行交易日**: `{plan.hk_execution_session.isoformat()}` (`09:48 HKT`, 节假日顺延=`{plan.hk_deferred_holiday}`)",
        f"- **美股执行交易日**: `{plan.us_execution_session.isoformat()}` (美东 `09:48 ET` / 开盘 `{plan.us_open_hkt}`, 节假日顺延=`{plan.us_deferred_holiday}`)",
        f"- **四策略组合配比**: {weight_line}",
        *allocator_lines,
        *(
            [f"- **调仓频率 (`{cadence_profile}`)**: " + " · ".join(cadence_parts)]
            if cadence_parts
            else []
        ),
        f"- **目标总仓位**: `{Decimal(plan.summary['total_invested_weight']):.2%}` (美股 `{Decimal(plan.summary['us_invested_weight']):.2%}` + 港股 `{Decimal(plan.summary['hk_invested_weight']):.2%}`，现金缓冲 `{Decimal(plan.summary['total_cash_buffer_weight']):.2%}`)",
        "",
        f"| 标的 | IBKR代码 | 市场/交易所 | 币种 | 组合目标权重 | 每手股数 (Lot) | {ref_label} | 防御回退标的 |",
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | :--- |",
    ]
    for t in plan.targets:
        lines.append(
            f"| `{t.symbol}` | `{t.ibkr_symbol}` | `{t.market}/{t.exchange}` | `{t.currency}` | "
            f"`{t.portfolio_weight:.4%}` | `{t.lot_size}` | `{t.ref_close}` | `{t.defensive_fallback}` |"
        )
    return "\n".join(lines)


def _format_execution_markdown(title: str, rep: ExecutionReport) -> str:
    b = rep.batch
    ccy = b.currency
    lines = [
        f"## {title}",
        "",
        f"- **账户总净值估算**: `${b.total_equity_usd:,.2f} USD` (`HK${b.total_equity_hkd:,.2f} HKD` @ `{b.usdhkd_rate:.4f}`)",
        f"- **Phase B 可用无息现金额度 (`{ccy}`)**: `{rep.spendable_cash_before_buys:,.2f} {ccy}`",
        f"- **跳空/风控转入防御标的金额**: `{b.redirected_defensive_notional:,.2f} {ccy}`",
        "",
        "### 1. 逐标的跳空诊断与执行决策",
        "",
        "| 标的 | 当前持仓 | 目标股数 | 净变动 | 周五收盘 | 实时Mid | 跳空幅度 | 点差(bps) | 策略动作 | 订单类型 | 限价 | 分批股数 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | :--- | ---: | :--- |",
    ]
    for d in b.decisions:
        mid_s = f"{d.live_mid:.2f}" if d.live_mid is not None else "N/A"
        gap_s = f"{d.gap_pct:+.2%}" if d.gap_pct is not None else "N/A"
        sp_s = f"{d.spread_bps:.1f}" if d.spread_bps is not None else "N/A"
        lmt_s = str(d.limit_price) if d.limit_price is not None else "-"
        sty_s = d.order_style or "-"
        sl_s = ",".join(str(x) for x in d.slice_quantities) if d.slice_quantities else "-"
        lines.append(
            f"| `{d.symbol}` | {d.current_qty:,} | {d.desired_total_qty:,} | {d.delta_qty:+,} | "
            f"{d.ref_close:.2f} | {mid_s} | {gap_s} | {sp_s} | `{d.action.value}` | `{sty_s}` | {lmt_s} | {sl_s} |"
        )

    lines.extend(
        [
            "",
            f"### 2. 两阶段执行成交汇总 (Phase A 先卖 `{len(rep.phase_a_fills)}` 笔 -> Phase B 后买 `{len(rep.capped_phase_b_buys)}` 笔)",
            "",
        ]
    )
    all_fills = (*rep.phase_a_fills, *rep.phase_b_fills)
    if all_fills:
        lines.extend(
            [
                "| 阶段 | 订单号 | 标的 | 方向 | 委托股数 | 成交股数 | 成交均价 | 最终限价 | 追价次数 | 状态 |",
                "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
            ]
        )
        for idx, f in enumerate(all_fills):
            ph = "Phase A (Sell)" if idx < len(rep.phase_a_fills) else "Phase B (Buy)"
            lines.append(
                f"| `{ph}` | `{f.order_id}` | `{f.symbol}` | `{f.side}` | {f.requested_qty:,} | "
                f"{f.filled_qty:,} | {f.avg_fill_price:.4f} | {f.final_limit_price} | {f.reprice_count} | `{f.status}` |"
            )
    else:
        lines.append("_本阶段无新增委托订单。_")

    next_sec = 3
    if rep.fx_report is not None:
        fx = rep.fx_report
        lines.extend(
            [
                "",
                f"### {next_sec}. 跨币种自动换汇 (`{fx.pair}`)",
                "",
                "| 货币对 | 换汇方向 | 卖出金额 | 预计买入金额 | 汇率 | 订单号 | 状态 |",
                "| :--- | :--- | ---: | ---: | ---: | :--- | :--- |",
                (
                    f"| `{fx.pair}` | `{fx.sell_currency} -> {fx.buy_currency}` | "
                    f"{fx.sell_amount:,.2f} {fx.sell_currency} | "
                    f"{fx.estimated_buy_amount:,.2f} {fx.buy_currency} | "
                    f"{fx.rate:.4f} | `{fx.order_id}` | `{fx.status}` |"
                ),
            ]
        )
        if fx.settlement_warning:
            lines.append(f"- **交收提示**: {fx.settlement_warning}")
        next_sec += 1

    if rep.alerts:
        lines.extend(["", f"### {next_sec}. 风控与交收告警", ""])
        for al in rep.alerts:
            lines.append(f"- {al}")

    return "\n".join(lines)


def _format_fx_rebalance_markdown(title: str, rep: FxRebalanceReport) -> str:
    lines = [
        f"## {title}",
        "",
        f"- **账户总净值估算**: `${rep.total_equity_usd:,.2f} USD` (汇率 `USD.HKD={rep.usdhkd_rate:.4f}`)",
        f"- **换汇方向 (`direction`)**: `{rep.direction}`",
        f"- **目标换汇金额**: `${rep.requested_usd:,.2f} USD`",
    ]
    if rep.fx_report is not None:
        fx = rep.fx_report
        lines.extend(
            [
                "",
                "| 货币对 | 换汇方向 | 卖出金额 | 预计买入金额 | 汇率 | 订单号 | 状态 |",
                "| :--- | :--- | ---: | ---: | ---: | :--- | :--- |",
                (
                    f"| `{fx.pair}` | `{fx.sell_currency} -> {fx.buy_currency}` | "
                    f"{fx.sell_amount:,.2f} {fx.sell_currency} | "
                    f"{fx.estimated_buy_amount:,.2f} {fx.buy_currency} | "
                    f"{fx.rate:.4f} | `{fx.order_id}` | `{fx.status}` |"
                ),
            ]
        )
        if fx.settlement_warning:
            lines.append(f"- **交收提示**: {fx.settlement_warning}")
    else:
        lines.append("- _本次无需提交换汇委托（差额在死区阈值内或触发零融资守卫）。_")

    if rep.alerts:
        lines.extend(["", "### 风控与交收告警", ""])
        for al in rep.alerts:
            lines.append(f"- {al}")
    return "\n".join(lines)


def _find_latest_saved_plan(plans_dir: Path) -> Path | None:
    latest_alias = plans_dir / "latest_plan.json"
    if latest_alias.exists():
        return latest_alias
    dated = sorted(plans_dir.glob("plan_*.json"))
    return dated[-1] if dated else None


def _find_previous_plan_before(plans_dir: Path, target_asof: date) -> WeeklyPlan | None:
    """Return the most recent valid saved `plan_*.json` strictly older than `target_asof`."""
    if not plans_dir.exists():
        return None
    for cand_path in reversed(sorted(plans_dir.glob("plan_*.json"))):
        try:
            cand = load_weekly_plan(cand_path)
        except ValueError:
            continue
        if cand.asof_date < target_asof:
            return cand
    return None


def _cmd_plan(args: argparse.Namespace) -> int:
    asof = date.fromisoformat(args.asof) if args.asof else None
    reb_day: Literal["monday", "friday"] = "friday" if args.rebalance_day == "friday" else "monday"
    if asof is not None:
        target_asof = asof
    elif reb_day == "friday":
        target_asof = latest_completed_thursday_cutoff(datetime.now(UTC))
    else:
        target_asof = latest_completed_week_end("US", datetime.now(UTC).date())
    us_dir, hk_dir = _resolve_cache_dirs(args.data_dir, args.us_cache_dir, args.hk_cache_dir)

    prev_plan = _find_previous_plan_before(args.out_dir, target_asof)

    live_state = LiveSleeveState()
    if args.sync_ibkr_holdings:
        ib_cfg = IbkrConnectionConfig(
            host=args.host,
            port=args.port,
            client_id=args.client_id,
            account=args.account,
            market_data_type=args.market_data_type,
        )
        with IbAsyncBrokerAdapter(ib_cfg) as broker:
            pos = broker.get_positions()
            cash = broker.get_cash()
            fx = broker.get_usdhkd_rate()
            quotes = broker.get_quotes(list(pos.keys()))
            eq_usd = compute_portfolio_equity_usd(pos, cash, quotes, fx)
            if eq_usd > 0:
                pw: dict[str, float] = {}
                for sym, p in pos.items():
                    q = quotes.get(sym)
                    px = q.mid if (q and q.is_valid) else p.market_price
                    mv_usd = (p.quantity * px) if p.currency == "USD" else (p.quantity * px / fx)
                    pw[sym] = mv_usd / eq_usd
                live_state = LiveSleeveState.from_live_portfolio_weights(
                    pw, previous_plan=prev_plan
                )

    strategy_profile: Literal["hybrid-c", "bob1"] = (
        "bob1" if args.strategy_profile == "bob1" else "hybrid-c"
    )
    allocator_mode = parse_allocator_mode(args.allocator_mode, default="active_risk_hrp")
    if args.cadence == "uniform-1w":
        cadences = SleeveCadences.uniform_1w()
    elif args.cadence == "hybrid-c":
        cadences = SleeveCadences.hybrid_c()
    elif args.cadence == "bob1" or strategy_profile == "bob1":
        cadences = SleeveCadences.bob1()
    else:
        cadences = SleeveCadences.hybrid_c()

    plan = build_weekly_plan(
        asof_date=asof,
        refresh_data=args.refresh_data,
        data_dir=args.data_dir,
        us_cache_dir=us_dir,
        hk_cache_dir=hk_dir,
        sleeve_weights=None if strategy_profile == "bob1" else SleeveWeights(),
        live_state=live_state,
        cadences=cadences,
        rebalance_day=reb_day,
        previous_plan=prev_plan,
        strategy_profile=strategy_profile,
        allocator_mode=allocator_mode,
        state_dir=args.state_dir if strategy_profile == "bob1" else None,
    )
    out_file = args.out_dir / f"plan_{plan.asof_date.strftime('%Y%m%d')}.json"
    save_weekly_plan(plan, out_file)
    save_weekly_plan(plan, args.out_dir / "latest_plan.json")
    print(_format_plan_markdown(plan))
    print(f"\n已保存不可变签名计划文件: {out_file}")
    return 0


def _cmd_simulate_monday(args: argparse.Namespace) -> int:
    if args.plan is not None and args.plan.exists():
        plan = load_weekly_plan(args.plan)
    else:
        asof = date.fromisoformat(args.asof) if args.asof else date(2026, 11, 13)
        us_dir, hk_dir = _resolve_cache_dirs(args.data_dir, args.us_cache_dir, args.hk_cache_dir)
        plan = build_weekly_plan(
            asof_date=asof,
            refresh_data=False,
            data_dir=args.data_dir,
            us_cache_dir=us_dir,
            hk_cache_dir=hk_dir,
        )

    sgov_shares = 9_946
    sgov_px = 100.54
    init_usd_cash = 1_000_000.0 - (sgov_shares * sgov_px)  # $29.16 residual cash -> exact $1,000,000.00
    fx_rate = 7.80
    cfg = ExecutionPolicyConfig(poll_interval_sec=0.0)

    def _build_quotes(overrides: Mapping[str, tuple[float, float]]) -> dict[str, Quote]:
        q_map: dict[str, Quote] = {
            BOOTSTRAP_SOURCE_SYMBOL: _synthetic_quote(
                BOOTSTRAP_SOURCE_SYMBOL, sgov_px, gap_pct=0.0, spread_bps=2.0
            )
        }
        for t in plan.targets:
            gap, sp = overrides.get(t.symbol, (0.001, 5.0 if t.market == "US" else 14.0))
            q_map[t.symbol] = _synthetic_quote(
                t.symbol, float(t.ref_close), gap_pct=gap, spread_bps=sp
            )
        return q_map

    # ---------------- Scenario 1: Normal Smooth Transition from $1,000,000 SGOV.US ----------------
    normal_quotes = _build_quotes({})
    mock_normal = MockBrokerAdapter(
        positions={
            BOOTSTRAP_SOURCE_SYMBOL: PositionSnap(
                BOOTSTRAP_SOURCE_SYMBOL, sgov_shares, sgov_px, sgov_px, "USD"
            )
        },
        cash={
            "USD": CashSnap("USD", init_usd_cash, init_usd_cash, init_usd_cash),
            "HKD": CashSnap("HKD", 0.0, 0.0, 0.0),
        },
        quotes=normal_quotes,
        usdhkd_rate=fx_rate,
    )
    us_rep_normal = execute_market_rebalance(
        plan,
        mock_normal,
        market="US",
        dry_run=False,
        use_adaptive=True,
        bootstrap_fx_usd=300_000.0,
        allow_fx_convert=True,
        config=cfg,
    )
    hk_rep_normal = execute_market_rebalance(
        plan,
        mock_normal,
        market="HK",
        dry_run=False,
        use_adaptive=True,
        config=cfg,
    )

    # ---------------- Scenario 2: Injected Gap-Up / Gap-Down / Wide-Spread Shocks ----------------
    shock_overrides: dict[str, tuple[float, float]] = {
        "LLY.US": (0.045, 8.0),    # +4.5% moderate gap -> 50% staged + 50% to SHY.US
        "AAPL.US": (0.080, 10.0),  # +8.0% extreme surge -> SKIP_GAP_UP + 100% to SHY.US
        "DIS.US": (-0.048, 12.0),  # -4.8% weekend bad news -> SKIP_ADVERSE_GAP_DOWN + 100% to SHY.US
        "0669.HK": (0.072, 22.0),  # +7.2% HK surge -> SKIP_GAP_UP + 100% to 3053.HK
        "9999.HK": (0.008, 90.0),  # 90 bps wide HK spread -> PASSIVE_MID_LIMIT
    }
    shock_quotes = _build_quotes(shock_overrides)
    mock_shock = MockBrokerAdapter(
        positions={
            BOOTSTRAP_SOURCE_SYMBOL: PositionSnap(
                BOOTSTRAP_SOURCE_SYMBOL, sgov_shares, sgov_px, sgov_px, "USD"
            )
        },
        cash={
            "USD": CashSnap("USD", init_usd_cash, init_usd_cash, init_usd_cash),
            "HKD": CashSnap("HKD", 0.0, 0.0, 0.0),
        },
        quotes=shock_quotes,
        usdhkd_rate=fx_rate,
    )
    us_rep_shock = execute_market_rebalance(
        plan,
        mock_shock,
        market="US",
        dry_run=False,
        use_adaptive=True,
        bootstrap_fx_usd=300_000.0,
        allow_fx_convert=True,
        config=cfg,
    )
    hk_rep_shock = execute_market_rebalance(
        plan,
        mock_shock,
        market="HK",
        dry_run=False,
        use_adaptive=True,
        config=cfg,
    )

    sections = [
        _format_plan_markdown(plan),
        "",
        _format_execution_markdown(
            "场景一（正常平稳开盘）：$1,000,000 SGOV.US (9,946 股) -> 美股袖套切换", us_rep_normal
        ),
        "",
        _format_execution_markdown(
            "场景一（正常平稳开盘）：$300,000 换汇结算后 -> 港股袖套切换 (零融资利息)", hk_rep_normal
        ),
        "",
        _format_execution_markdown(
            "场景二（周末新闻跳空压力演练）：美股高开防追高 (+4.5%分步 / +8.0%熔断) 与利空跳空否决 (-4.8%)",
            us_rep_shock,
        ),
        "",
        _format_execution_markdown(
            "场景二（周末新闻跳空与宽点差演练）：港股 0669.HK (+7.2%) 熔断转 3053.HK 与 9999.HK (90bps) 被动中枢限价",
            hk_rep_shock,
        ),
        "",
        "## 零融资利息 (Zero-Margin-Interest) 首次建仓交收指引",
        "",
        "- **Monday 22:48 HKT (`09:48 ET`)**: 执行 `US` 阶段：Phase A 卖出全部 `9,946` 股 `SGOV.US`（`T+1` 周二交收），Phase B 同市场买入 `68.25%` 美股组合（同为 `T+1` 周二交收，**0 融资利息**），保留 `$317,500 USD` 现金。",
        "- **Tuesday 21:30 HKT (美股 `T+1` 现金交收完成后)**: 提交 `IDEALPRO` `USD.HKD` 换汇 `$300,000 USD -> ~HK$2,340,000 HKD`（完全使用已交收美元，避免隔夜货币借贷利息）。",
        "- **港股已交收现金到账后 (`09:48 HKT`)**: 执行 `HK` 阶段，程序自动校验 `SettledCash(HKD)` 上限，按精确每手股数与 HKEX 价位表买入 `3053.HK` 与 7 只南向蓝筹股，全程 **0 港元融资利息**。",
    ]
    print("\n".join(sections))
    return 0


def _cmd_execute(args: argparse.Namespace) -> int:
    plan_path = args.plan or _find_latest_saved_plan(Path("plans"))
    if plan_path is None or not plan_path.exists():
        raise FileNotFoundError(
            "No plan JSON found; pass --plan plans/plan_YYYYMMDD.json or run `fundconnect-bot plan` first."
        )
    plan = load_weekly_plan(plan_path)
    dry_run = not bool(args.live)
    mkt: Literal["US", "HK"] = "HK" if args.market == "HK" else "US"

    if args.enforce_session_date:
        tz = HK_TZ if mkt == "HK" else NY_TZ
        today_local = datetime.now(tz).date()
        scheduled_sess = plan.hk_execution_session if mkt == "HK" else plan.us_execution_session
        if today_local < scheduled_sess:
            print(
                f"[HOLIDAY_DEFERRED] {mkt} exchange is closed on {today_local.isoformat()}; "
                f"execution automatically deferred to {scheduled_sess.isoformat()}."
            )
            return 0
        if today_local > scheduled_sess:
            print(
                f"[SESSION_ALREADY_PASSED] {mkt} scheduled execution session {scheduled_sess.isoformat()} "
                f"is before today ({today_local.isoformat()}); skipping."
            )
            return 0

    ib_cfg = IbkrConnectionConfig(
        host=args.host,
        port=args.port,
        client_id=args.client_id,
        account=args.account,
        market_data_type=args.market_data_type,
    )
    pol_cfg = ExecutionPolicyConfig()

    with IbAsyncBrokerAdapter(ib_cfg) as broker:
        rep = execute_market_rebalance(
            plan,
            broker,
            market=mkt,
            dry_run=dry_run,
            use_adaptive=args.use_adaptive,
            bootstrap_fx_usd=args.bootstrap_fx_usd,
            allow_fx_convert=args.allow_fx_convert,
            auto_fx_rebalance=args.auto_fx_rebalance,
            state_dir=args.state_dir,
            config=pol_cfg,
        )
    mode_label = "DRY-RUN 演练模式 (未发送真实委托)" if dry_run else "LIVE 实盘/模拟盘委托模式"
    print(_format_execution_markdown(f"IBKR {mkt} 执行报告 — {mode_label}", rep))
    if rep.state_path is not None and not dry_run:
        print(f"\n已持久化幂等状态文件: {rep.state_path}")
    return 0


def _cmd_fx_rebalance(args: argparse.Namespace) -> int:
    plan_path = args.plan or _find_latest_saved_plan(Path("plans"))
    if plan_path is None or not plan_path.exists():
        raise FileNotFoundError(
            "No plan JSON found; pass --plan plans/plan_YYYYMMDD.json or run `fundconnect-bot plan` first."
        )
    plan = load_weekly_plan(plan_path)
    dry_run = not bool(args.live)
    mkt_opt: Literal["US", "HK"] | None = (
        None if args.market == "auto" else ("HK" if args.market == "HK" else "US")
    )

    ib_cfg = IbkrConnectionConfig(
        host=args.host,
        port=args.port,
        client_id=args.client_id,
        account=args.account,
        market_data_type=args.market_data_type,
    )
    pol_cfg = ExecutionPolicyConfig()

    with IbAsyncBrokerAdapter(ib_cfg) as broker:
        rep = execute_fx_rebalance_only(
            plan,
            broker,
            market=mkt_opt,
            dry_run=dry_run,
            state_dir=args.state_dir,
            config=pol_cfg,
        )
    mode_label = "DRY-RUN 演练模式 (未发送真实委托)" if dry_run else "LIVE 实盘/模拟盘委托模式"
    print(_format_fx_rebalance_markdown(f"IBKR 独立跨币种换汇报告 — {mode_label}", rep))
    if rep.state_path is not None and not dry_run:
        print(f"\n已持久化幂等状态文件: {rep.state_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ib_defaults = IbkrConnectionConfig.from_env()
    parser = argparse.ArgumentParser(
        prog="fundconnect-bot",
        description="Weekly composite portfolio calculator & gap-safe IBKR execution bot.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. plan
    p_plan = sub.add_parser("plan", help="Compute immutable weekly Monday plan_YYYYMMDD.json")
    p_plan.add_argument("--asof", type=str, default=None, help="Friday decision date (YYYY-MM-DD)")
    mode_grp = p_plan.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--refresh-data",
        action="store_true",
        help="Pull fresh live data from IndexOne + Tushare + Cryptoracle",
    )
    mode_grp.add_argument(
        "--from-cache",
        action="store_true",
        help="Evaluate directly from cached Parquet datasets (default)",
    )
    p_plan.add_argument("--data-dir", type=Path, default=Path("data"))
    p_plan.add_argument("--us-cache-dir", type=Path, default=None)
    p_plan.add_argument("--hk-cache-dir", type=Path, default=None)
    p_plan.add_argument("--out-dir", type=Path, default=Path("plans"))
    p_plan.add_argument(
        "--strategy-profile",
        choices=["bob1", "hybrid-c"],
        default="bob1",
        help="Composite strategy profile (default bob1: ActiveRisk-HRP + v2/v4 sleeves; hybrid-c: legacy v1)",
    )
    p_plan.add_argument(
        "--allocator-mode",
        choices=["active_risk_hrp", "hrp_strategic", "minvar_lw"],
        default="active_risk_hrp",
        help="BoB #1 monthly causal portfolio allocator mode (default active_risk_hrp: F2 de-cash-trap HRP)",
    )
    p_plan.add_argument(
        "--state-dir",
        type=Path,
        default=Path("state"),
        help="State directory for BoB #1 sleeve history and monthly allocation state",
    )
    p_plan.add_argument(
        "--cadence",
        choices=["hybrid-c", "uniform-1w", "bob1"],
        default=None,
        help="Optional rebalance cadence override (auto: bob1=1W/Stag2W, hybrid-c=2W/1W/1W/2W)",
    )
    p_plan.add_argument(
        "--rebalance-day",
        choices=["monday", "friday"],
        default="monday",
        help="Weekly execution day: monday (uses Friday close) or friday (uses Thursday close)",
    )
    p_plan.add_argument(
        "--sync-ibkr-holdings",
        action="store_true",
        help="Read live IBKR holdings for week-to-week hysteresis & drift bands",
    )
    p_plan.add_argument("--host", type=str, default=ib_defaults.host)
    p_plan.add_argument("--port", type=int, default=ib_defaults.port)
    p_plan.add_argument("--client-id", type=int, default=ib_defaults.client_id)
    p_plan.add_argument("--account", type=str, default=ib_defaults.account)
    p_plan.add_argument(
        "--market-data-type",
        type=int,
        choices=[1, 2, 3, 4],
        default=ib_defaults.market_data_type,
        help="IBKR market data type (1=Live, 2=Frozen, 3=Delayed, 4=Delayed-Frozen; default 4)",
    )
    p_plan.set_defaults(func=_cmd_plan)

    # 2. simulate-monday
    p_sim = sub.add_parser(
        "simulate-monday",
        help="Simulate $1,000,000 SGOV.US transition under normal & shock quotes",
    )
    p_sim.add_argument("--plan", type=Path, default=None, help="Optional saved plan_YYYYMMDD.json")
    p_sim.add_argument("--asof", type=str, default="2026-11-13")
    p_sim.add_argument("--data-dir", type=Path, default=Path("data"))
    p_sim.add_argument("--us-cache-dir", type=Path, default=None)
    p_sim.add_argument("--hk-cache-dir", type=Path, default=None)
    p_sim.set_defaults(func=_cmd_simulate_monday)

    # 3. execute
    p_exec = sub.add_parser("execute", help="Execute HK or US sleeve against IBKR TWS / Gateway")
    p_exec.add_argument(
        "--plan",
        type=Path,
        default=None,
        help="Path to plan_YYYYMMDD.json (defaults to plans/latest_plan.json)",
    )
    p_exec.add_argument("--market", choices=["HK", "US"], required=True)
    exec_mode = p_exec.add_mutually_exclusive_group()
    exec_mode.add_argument("--dry-run", action="store_true", default=True)
    exec_mode.add_argument("--live", action="store_true", help="Transmit live orders to IBKR")
    p_exec.add_argument(
        "--enforce-session-date",
        action="store_true",
        help="Only execute when local exchange date matches plan.<market>_execution_session (for Mon..Wed timers)",
    )
    p_exec.add_argument(
        "--use-adaptive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Use IBKR Adaptive algo orders on US SMART",
    )
    p_exec.add_argument(
        "--bootstrap-fx-usd",
        type=float,
        default=0.0,
        help="USD amount to reserve/convert into HKD during initial SGOV transition",
    )
    p_exec.add_argument(
        "--allow-fx-convert",
        action="store_true",
        help="Submit IDEALPRO/FXCONV USD.HKD FX conversion order",
    )
    p_exec.add_argument(
        "--auto-fx-rebalance",
        action="store_true",
        default=False,
        help="Enable automatic bidirectional USD <-> HKD cross-currency rebalancing toward plan market budgets",
    )
    p_exec.add_argument("--state-dir", type=Path, default=Path("state"))
    p_exec.add_argument("--host", type=str, default=ib_defaults.host)
    p_exec.add_argument("--port", type=int, default=ib_defaults.port)
    p_exec.add_argument("--client-id", type=int, default=ib_defaults.client_id)
    p_exec.add_argument("--account", type=str, default=ib_defaults.account)
    p_exec.add_argument(
        "--market-data-type",
        type=int,
        choices=[1, 2, 3, 4],
        default=ib_defaults.market_data_type,
        help="IBKR market data type (1=Live, 2=Frozen, 3=Delayed, 4=Delayed-Frozen; default 4)",
    )
    p_exec.set_defaults(func=_cmd_execute)

    # 4. fx-rebalance
    p_fx = sub.add_parser(
        "fx-rebalance",
        help="Run standalone settled-cash bidirectional USD <-> HKD FX rebalance",
    )
    p_fx.add_argument(
        "--plan",
        type=Path,
        default=None,
        help="Path to plan_YYYYMMDD.json (defaults to plans/latest_plan.json)",
    )
    p_fx.add_argument(
        "--market",
        choices=["auto", "US", "HK"],
        default="auto",
        help="Restrict FX direction to US (USD->HKD), HK (HKD->USD), or auto (default)",
    )
    fx_mode = p_fx.add_mutually_exclusive_group()
    fx_mode.add_argument("--dry-run", action="store_true", default=True)
    fx_mode.add_argument("--live", action="store_true", help="Transmit live FX order to IBKR")
    p_fx.add_argument("--state-dir", type=Path, default=Path("state"))
    p_fx.add_argument("--host", type=str, default=ib_defaults.host)
    p_fx.add_argument("--port", type=int, default=ib_defaults.port)
    p_fx.add_argument("--client-id", type=int, default=ib_defaults.client_id)
    p_fx.add_argument("--account", type=str, default=ib_defaults.account)
    p_fx.add_argument(
        "--market-data-type",
        type=int,
        choices=[1, 2, 3, 4],
        default=ib_defaults.market_data_type,
        help="IBKR market data type (1=Live, 2=Frozen, 3=Delayed, 4=Delayed-Frozen; default 4)",
    )
    p_fx.set_defaults(func=_cmd_fx_rebalance)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_env_file_defaults()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
