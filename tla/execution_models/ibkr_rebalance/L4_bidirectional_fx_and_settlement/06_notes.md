# 06_notes — L4_BidirectionalFxAndSettlement

- **2026-11-27**: Authored `L4_BidirectionalFxAndSettlement.tla` modeling bidirectional `USD <-> HKD` auto-FX (`execute_market_rebalance(..., auto_fx_rebalance=True)` + `execute_fx_rebalance_only`), `min_fx_rebalance_usd` deadband, `FXCONV -> IDEALPRO` fallback + Virtual FX exclusion, `ZERO_MARGIN_FX_GUARD` / `ZERO_MARGIN_HKD_FX_GUARD`, `T+2` unsettled FX isolation (`L2-B1` & `require_settled_hkd`), Phase B cash reservation for blocked/rejected/disallowed/working FX, and crash-before/after-FX-checkpoint retry idempotency.
- **IBKR `SettledCash` denotation**: Verified against `tests/fake_tws_server.py:524-548` that IBKR `SettledCash` equals `max(0, cleared - worst_future_outflow)` (`Min3(cleared, cleared + pend[1], cleared + pend[1] + pend[2])`), matching same-value-date inflows/outflows while keeping unsettled future inflows out of `SettledCash`.
- **Verification**: Primary (`7,614` gen / `5,774` dist, depth 16, 1s) & scale (`10,076` gen / `7,840` dist, depth 17, 1s) both PASS with `25 / 25` action coverage (`0` dead actions) and zero warnings.

## Review Finding `R-FX-1` Validation (`2026-11-27` — `L4_BidirectionalFxAndSettlement_v2`)
- **Disposition**: Review Finding **`R-FX-1`** (`#149` from `@bob1-tla-reviewer`) — **`retired(fixed, validated by L4_BidirectionalFxAndSettlement_v2)`**.
- **Root cause fixed**: `USD -> HKD` `ZERO_MARGIN_FX_GUARD` previously compared against raw `fx_req_usd`, omitting `round(fx_req_usd)` (which could round `.50..99` up by `$1`) and IBKR's `$2.00` minimum USD FX commission.
- **Verified code changes modeled**:
  - `src/fundconnect_bot/execution/policy.py:310-324`: Added `_compute_usd_fx_required(fx_usd, config, *, include_fee_buffer=True)` covering `round(fx_usd)` + `max(usd_qty * fee_mult, usd_qty + 2.5)` (`FxFeeUsd` in TLA+).
  - `src/fundconnect_bot/execution/policy.py:1423-1546, 1914-1925`: Wired `fx_usd_needed` into `ZERO_MARGIN_FX_GUARD`, `reserve_local`, `fx_deduct_local`, and working FX reservations across both `execute_market_rebalance` and `execute_fx_rebalance_only`.
  - `tests/test_e2e_tws_mock.py:2727-2845`: Added `test_e2e_r_fx_1_usd_to_hkd_rounding_and_fee_buffer_guard` (`29/29` PASS).
- **TLC verification (`L4_BidirectionalFxAndSettlement_v2.tla`, 9 scenarios incl. explicit `US_AUTO_FX_FEE_BOUNDARY` witness)**:
  - Primary `_v2.cfg` (`FxFeeUsd=1`): `7,644` gen / `5,795` dist, depth `16`, `1s` — **PASS**, `25/25` actions (`0` dead).
  - Scale `_v2_scale.cfg` (`FxFeeUsd=2`, `FullFaultMatrix=TRUE`): `9,416` gen / `7,284` dist, depth `17`, `1s` — **PASS**, `25/25` actions (`0` dead).
  - Re-anchored `L0..L4` `anchors.lock` after `policy.py` shifts: `5,962` anchor lines across `6` locks, `0 changed`, zero warnings.
