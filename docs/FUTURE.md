# Future / Not Yet Implemented

Features listed here are **planned but not built**. Do not treat them as active until the Phase column says ✅.

| Feature | Phase | Notes |
|---------|-------|-------|
| Polymarket CLOB V2 execution | Phase 1 | py-clob-client-v2 scaffolding exists. Dynamic fee lookup and pUSD/API preflight are in place; live fill/reconciliation still pending. |
| pUSD collateral onramp | Phase 1 | Preflight detects missing pUSD balance/allowance. `wrap()` call on Collateral Onramp contract is still required for API operators. |
| FastLane Atlas MEV bundles | Deferred | FastLane Atlas acquired by Chainlink Jan 2026; merging into Chainlink SVR. Re-evaluate after SVR docs stabilise. |
| Chainlink Data Streams custom integration | Deferred | Polymarket already settles via Chainlink. No need to mirror unless we need oracle-timing signals (unlikely post-30s no-trade zone). |
| Calibration filters active in V3 signal path | Phase 3+ | CalibrationAdjuster, HourlySignalFilter, LongshotBiasFilter exist in market_calibration.py and are used by the parent SignalGenerationStrategy but bypassed by V3's own edge gate. Enable only if Phase 3 shadow data shows they improve Sharpe. |
| Honest backtest (real L2 replay) | Phase 2 | Current backtest uses synthetic OBI from OHLCV. Phase 2 adds a data recorder and CLOB-replay executor. |
| Shadow validation & Sharpe gate | Phase 3 | Run strategy in log-only mode for ≥10 trading days before any live capital. |
| Nautilus PolymarketLiveExecClientFactory | Phase 4 | Currently HTTP-only stub. Waiting on NautilusTrader issue #3844 or rolling in-house V2 adapter. |
| FastLane / Chainlink SVR OEV recapture | Phase 4+ | Only worth building if shadow data shows it would pay for itself. |
| Market-making (maker rebate) strategy | Phase 6 (conditional) | Build only if Phase 3 directional shadow Sharpe < 1.0. Two-sided maker quotes near midpoint, inventory-based risk. |
| Live capital deployment | Phase 5 | After Phase 4 paper confirms reconciliation. Capital TBD based on shadow Sharpe. |
