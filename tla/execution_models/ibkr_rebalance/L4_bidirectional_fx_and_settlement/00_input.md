# 00_input — L4_BidirectionalFxAndSettlement  (FROZEN at close)

## Inputs from the previous level
- `L0_GapSizingAndHkex` (`L0_GapSizingAndHkex_v2`): Deterministic Sell-before-Buy batch ordering and board-lot rounding (`src/fundconnect_bot/execution/policy.py:617-755`).
- `L1_TwsWalkLimitAndRaces` (`L1_TwsWalkLimitAndRaces_v2`): Walk-limit order fill outcomes `{"FILLED", "PARTIAL", "WORKING", "REJECTED"}` and single-order cancel/modify race safety (`src/fundconnect_bot/execution/broker.py:427-626`).
- `L2_TwoPhaseCashSettlement` (`L2_TwoPhaseCashSettlement_v2`): Physical `FXCONV` routing, `L2-B1` USD settled-cash gating against unsettled `T+2` FX proceeds, `ZERO_MARGIN_FX_GUARD` on `USD -> HKD`, and `apply_cash_cap_to_buys` (`src/fundconnect_bot/execution/policy.py:1161-1230`).
- `L3_CrashRetryIdempotency` (`L3_CrashRetryIdempotency_v2`): Cross-`clientId` `ib.reqAllOpenOrders()` deduplication (`src/fundconnect_bot/execution/broker.py:375-425`), persisted `ExecutionState.completed_intents` (`FILLED`-only equity checkpoints, pre-Phase-B FX checkpoint), and `:cap:{orig}:{scaled}` scaled-buy intent IDs (`src/fundconnect_bot/execution/policy.py:1218-1226`).

## New code references modeled at this level
- `src/fundconnect_bot/config.py:186-217` — `SleeveWeights` with `shy_overflow` included in `us_total` market budget.
- `src/fundconnect_bot/config.py:258-265` — `ExecutionPolicyConfig` bidirectional FX parameters: `require_settled_hkd = True`, `min_fx_rebalance_usd = 25_000.0`, `fx_limit_slippage_hkd = 0.0005`, `require_settled_usd_for_fx = True`, `hk_fx_fee_buffer_bps = 5.0`.
- `src/fundconnect_bot/execution/broker.py:262-288` — `IbAsyncBrokerAdapter.get_positions`: filters `sec_type not in ("", "STK")` so `IDEALPRO` Virtual FX positions (`secType="CASH"`) never pollute equity position valuations or FX need calculations.
- `src/fundconnect_bot/execution/broker.py:290-373` — `IbAsyncBrokerAdapter.get_cash`: parses per-currency `CashBalance`/`TotalCashBalance`, `SettledCash`/`SettledCashByDate` (`d0` segment), and Base-Currency `AvailableFunds` (non-base `HKD` falls back to `total_cash`).
- `src/fundconnect_bot/execution/broker.py:375-425` — `IbAsyncBrokerAdapter.get_open_orders`: `ib.reqAllOpenOrders()` normalizing both `SELL` and `BUY` `CASH` `USD.HKD` open orders across all `clientId`s.
- `src/fundconnect_bot/execution/broker.py:628-683` — `IbAsyncBrokerAdapter.convert_usd_to_hkd`: `Forex("USDHKD", exchange="FXCONV")` with Error-200 fallback to `IDEALPRO` (`SELL` limit order at `rate - 0.0005`).
- `src/fundconnect_bot/execution/broker.py:685-743` — `IbAsyncBrokerAdapter.convert_hkd_to_usd`: `Forex("USDHKD", exchange="FXCONV")` with Error-200 fallback to `IDEALPRO` (`BUY` limit order at `rate + 0.0005`).
- `src/fundconnect_bot/execution/policy.py:49-51` — `_ACCEPTED_FX_STATUSES = {"FILLED", "SUBMITTED", "PRESUBMITTED", "PENDINGSUBMIT", "APIPENDING"}`.
- `src/fundconnect_bot/execution/policy.py:209-323` — `_plan_market_budget_weights`, `compute_cross_currency_fx_need` (`min_fx_rebalance_usd` deadband in both directions), `_compute_hkd_fx_required` (worst-case HKD outlay with limit slippage + `hk_fx_fee_buffer_bps` + `$2.5` min commission floor), and `_invoke_fx_convert`.
- `src/fundconnect_bot/execution/policy.py:1161-1230` — `compute_spendable_cash` and `apply_cash_cap_to_buys`.
- `src/fundconnect_bot/execution/policy.py:1279-1764` — `execute_market_rebalance(..., auto_fx_rebalance=True)`: bidirectional `US` (`USD -> HKD`) and `HK` (`HKD -> USD`) auto-FX, `ZERO_MARGIN_FX_GUARD` & `ZERO_MARGIN_HKD_FX_GUARD` (allowing matched same-session `T+2` SEHK sells to fund `T+2` HKD->USD FX), pre-Phase-B `save_execution_state(fx_intent_id)` checkpoint, Phase B reservation (`reserve_local`) for blocked/rejected/disallowed/working FX, `L2-B1` `require_settled_for_buys=True` on USD auto-FX buys, and post-FX `eff_cash` deduction.
- `src/fundconnect_bot/execution/policy.py:1767-1962` — `execute_fx_rebalance_only`: standalone inter-session settled-cash `USD <-> HKD` rebalance sharing exact `state_path` and `fx_intent_id` with `execute_market_rebalance`.
- `tests/fake_tws_server.py:524-548` — IBKR `SettledCash` clearing semantics (`cleared - worst_future_cumulative_outflow`, matching same-value-date inflows/outflows while isolating unsettled future inflows).
- `tests/fake_tws_server.py:1014-1035` — `USD.HKD` spot FX `T+2` clearing ledger postings for both `SELL` (`USD -> HKD`) and `BUY` (`HKD -> USD`).

## Properties to check
- `TypeOK` (safety): All state variables stay within well-typed domains.
- `NoMarginBorrowingUSD` (safety, developer-expectation): `cleared_usd >= 0`, `min_cleared_usd >= 0`, and `BrokerMinPathUsd >= 0` across every clearing day `T+0..MaxDay` and along every scheduled future settlement path.
- `NoMarginBorrowingHKD` (safety, developer-expectation): `cleared_hkd >= 0`, `min_cleared_hkd >= 0`, and `BrokerMinPathHkd >= 0` across every clearing day `T+0..MaxDay` and along every scheduled future settlement path.
- `NoDuplicateFxConversion` (safety, developer-expectation): At most ONE filled FX conversion per direction (`fx_filled_usd_hkd <= 1`, `fx_filled_hkd_usd <= 1`) across Run 1 + Run 2 (including crash-before/after-checkpoint and `execute_fx_rebalance_only` <-> `execute_market_rebalance` handoffs), and `IDEALPRO_FALLBACK` (with Virtual FX creation) only occurs when `FXCONV` fails qualification.
- `NoBuyOverspendAfterFx` (safety, developer-expectation): Phase B buy outlay never exceeds `spendable_cash` computed after FX execution or FX cash reservation (`last_buy_outlay <= last_spendable`), and all pending settlement buckets drain cleanly by `step = "DONE"`.
- `FxDeadbandHonored` (safety, developer-expectation): No FX order is ever submitted when cross-currency imbalance `< MinFxDeadband`, and below-deadband scenarios emit zero FX orders.
- `ZeroDeadlock` (safety + TLC native deadlock check): Every non-terminal control state satisfies at least one enabled progress transition, and `CHECK_DEADLOCK TRUE` reports zero unintended deadlocks.

## Supplied context and its verification status
- Bidirectional `USD <-> HKD` auto-FX with `min_fx_rebalance_usd` deadband, `FXCONV -> IDEALPRO` fallback, `ZERO_MARGIN_FX_GUARD` / `ZERO_MARGIN_HKD_FX_GUARD`, `T+2` unsettled FX isolation, Phase B cash reservation, shared `execute_fx_rebalance_only` / `execute_market_rebalance` `ExecutionState` + `reqAllOpenOrders` idempotency — **VERIFIED** directly at `src/fundconnect_bot/config.py:258-265`, `src/fundconnect_bot/execution/broker.py:262-425, 628-743`, and `src/fundconnect_bot/execution/policy.py:49-51, 209-323, 1161-1962`.
