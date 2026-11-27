# 05_output — L4_BidirectionalFxAndSettlement  (FROZEN at close)

## What this level proved
- **`NoMarginBorrowingUSD` & `NoMarginBorrowingHKD`**: Across all 8 bidirectional FX, settlement-timing, crash/retry, and cross-leg scenarios (`5,774` distinct states primary; `7,840` distinct states scale), both cleared cash (`T+0..T+5`) and IBKR's future-path minimum balance (`BrokerMinPath`) remain strictly `>= 0` in BOTH `USD` and `HKD` even under margin-inflated `AvailableFunds` (`+10` / `+25`) and worst-case HKD FX limit slippage + fee buffers.
  - `ZERO_MARGIN_FX_GUARD` (`src/fundconnect_bot/execution/policy.py:1460-1474`) safely blocks `USD -> HKD` when USD cash is only `T+1` unsettled, reserves USD from Phase B buys, and allows `execute_fx_rebalance_only` to convert on `T+1`.
  - `ZERO_MARGIN_HKD_FX_GUARD` (`src/fundconnect_bot/execution/policy.py:1591-1607`) safely credits matched same-session `T+2` SEHK sell proceeds toward `T+2` `HKD -> USD` FX while blocking unsettled prior inflows (`total > settled < fx_hkd_needed`) until clearing on `T+2`.
  - `L2-B1` USD settled-cash gating (`src/fundconnect_bot/execution/policy.py:1659-1668`) isolates unsettled `T+2` `HKD -> USD` FX proceeds from `T+1` US equity buys on `Day 0`, while permitting clean US buys after `T+2` settlement.
- **`NoDuplicateFxConversion`**: Across `CrashBeforeFxCheckpoint`, `CrashAfterFxCheckpoint`, TWS `WORKING`/`FILLED`/`CANCELED` inter-run outcomes, and `execute_fx_rebalance_only` <-> `execute_market_rebalance` handoffs, at most one FX conversion per direction ever fills (`fx_filled_usd_hkd <= 1`, `fx_filled_hkd_usd <= 1`). `IDEALPRO_FALLBACK` only fires when `FXCONV` qualification fails (`src/fundconnect_bot/execution/broker.py:655-660, 715-720`), and its Virtual FX position is excluded from `get_positions()` (`broker.py:267-269`).
- **`NoBuyOverspendAfterFx`**: Phase B buys never exceed post-FX / post-reservation `spendable_cash` (`last_buy_outlay <= last_spendable`), including when FX is blocked by guards, rejected, disallowed (`allow_fx_convert=False`), or `WORKING` on TWS (`policy.py:1517-1518, 1651-1655`).
- **`FxDeadbandHonored`**: `compute_cross_currency_fx_need` (`src/fundconnect_bot/execution/policy.py:291-307`) never submits FX orders below `min_fx_rebalance_usd` in either direction.
- **`ZeroDeadlock`**: Both `INVARIANT ZeroDeadlock` and TLC native `CHECK_DEADLOCK TRUE` pass cleanly across all reachable states.

## Finding
- None — all bidirectional FX execution, settlement-isolation, deadband, fallback-routing, and crash-retry contracts hold cleanly in production code.

## Fidelity & coverage
- Fidelity: 24 `Next` actions + `Init` directly anchored to `src/fundconnect_bot/config.py:186-265`, `src/fundconnect_bot/execution/broker.py:262-425, 628-743`, `src/fundconnect_bot/execution/policy.py:49-51, 209-323, 1161-1962`, and `tests/fake_tws_server.py:524-548, 1014-1035`; verbatim two-snapshot `pre_c` / `after_sells_c` cash equations and IBKR `cleared - worst_outflow` settlement ledger.
- Model coverage: `coverage.sh L4_BidirectionalFxAndSettlement.tla --all-cfgs --det` — **`25 / 25` actions fired (`0` dead actions)** across BOTH primary (`5,774` distinct, depth `16`, `1s`) and scale (`7,840` distinct, depth `17`, `1s`) cfgs.

## Exports
- Complete execution-layer verification closure (`L0..L4`) for BoB #1 bidirectional `USD <-> HKD` rebalancing, ready for independent adversarial review (`bob1-tla-reviewer`).
