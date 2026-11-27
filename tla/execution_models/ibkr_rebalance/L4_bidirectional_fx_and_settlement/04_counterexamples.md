# 04_counterexamples — L4_BidirectionalFxAndSettlement

No safety, settlement, deduplication, deadband, or deadlock violations were found.

All 7 invariants (`TypeOK`, `NoMarginBorrowingUSD`, `NoMarginBorrowingHKD`, `NoDuplicateFxConversion`, `NoBuyOverspendAfterFx`, `FxDeadbandHonored`, `ZeroDeadlock`) and TLC's built-in deadlock check passed across `5,774` distinct states (`L4_BidirectionalFxAndSettlement.cfg`) and `7,840` distinct states (`L4_BidirectionalFxAndSettlement_scale.cfg`) with `25 / 25` action coverage (`0` dead actions).
