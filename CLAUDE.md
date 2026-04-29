# Project Diamond — AI Instructions

## 1. Core Architecture & Philosophy
- **Framework:** NautilusTrader (Python frontend, Rust backend).
- **Concurrency:** Actor-based. NEVER use `threading` or blocking `sleep` inside Nautilus strategies or actors. The log-flusher background thread in `src/strategy.py` is a standalone helper — not a Nautilus component — and is the only permitted exception.
- **Fail-Fast:** "Crash-only" design. Validate inputs immediately; let Nautilus panic on invalid Rust types.
- **Strategy:** 5-Minute High-Frequency Prediction on Polymarket BTC up/down markets.
    - **Signal:** Binance Futures OBI, CVD, Momentum, Funding Rate.
    - **Pricing:** Binary Option Black-Scholes + Polymarket V2 taker fee curve.
    - **Execution:** Polymarket CLOB V2 via py-clob-client-v2 (Phase 1, in progress).

## 2. Critical Coding Rules (NautilusTrader)
**Violating these rules causes immediate backend crashes.**
- **NO FLOATS FOR MONEY:** Never use raw Python `float` for prices or quantities.
    - ❌ Bad: `price = 95000.50`
    - ✅ Good: `price = Price.from_str("95000.50")` or `qty = instrument.make_qty(0.1)`
- **Type Hinting:** All method arguments and return types must be strictly typed.
- **Config Pattern:** Use `TradingNodeConfig` objects, not dicts.
- **Symbology:**
    - Binance Perps: `InstrumentId.from_str("BTCUSDT-PERP.BINANCE")`
    - Polymarket: CTF token IDs loaded via `PolymarketInstrumentProvider`.

## 3. Current Reality (as of 2026-04-29)
| Component | Status |
|-----------|--------|
| Binance signal feeds | ✅ Working — OBI, CVD, Bar, FundingRate |
| Pricing engine | ✅ Working — Binary B-S, V2 fee curve |
| V3ProductionStrategy | ✅ Working — signals, Kelly, no-trade zone, staleness panic |
| Polymarket CLOB execution | 🔴 **Broken** — V1 client invalid post 2026-04-28 cutover. Migrate to py-clob-client-v2. |
| pUSD collateral | 🔴 **Not implemented** — need wrap() via Collateral Onramp |
| Backtest fidelity | ⚠️ Poor — synthetic OBI from OHLCV; Phase 2 will fix |
| Shadow validation | ⏳ Not started |
| Live trades | **0** — no P&L baseline |

See `docs/FUTURE.md` for everything aspirational. Do NOT add it back into this file.

## 4. 5-Minute Prediction Specifics
- **Pricing:** `FairValue_Yes = e^{-rT} × N(d_2)` (Binary Cash-or-Nothing call).
- **Fee curve (V2):** `taker_fee = 1.56% × 4 × p × (1-p)`, peaks 1.56% at p=0.5.
- **Edge gate:** `|FV - market_price| > taker_fee + 0.04` (MIN_EDGE = 4%).
- **Data:** `OrderBookDepth10` for OBI, `TradeTick` for CVD, 1-min `Bar` for vol, `FundingRateUpdate` for background bias.
- **No-trade zone:** last 30s of every 5-min window.
- **Staleness panic:** halt if Binance→engine lag > 500ms.
- **Resolution:** Polymarket settles via Chainlink Data Streams — we do NOT need a custom oracle integration.

## 5. Preferred Workflow
1. **Plan Mode:** For complex logic changes, generate a plan first.
2. **Three-File Structure (live path):**
    - `src/v3_strategy.py`: V3ProductionStrategy — the only live strategy.
    - `src/config.py`: TradingNodeConfig wiring.
    - `run_paper.py`: Entry point for TradingNode.
3. **Verification:** Run `pyright .`, `ruff check .`, `pytest tests/ -v` before any commit.
4. **Backtest:** Until Phase 2 is done, treat `run_backtest.py` results as approximations only.

## 6. Common Commands
- **Run Paper Trading:** `uv run python run_paper.py`
- **Run Backtest:** `uv run python run_backtest.py --days 30`
- **Run Dashboard:** `uv run streamlit run dashboard.py`
- **Run Tests:** `uv run pytest tests/ -v`
- **Type Check:** `pyright .`
- **Format:** `ruff format .`

## 7. Phase 1 Priority: CLOB V2 Migration
The next task is migrating execution to Polymarket CLOB V2. Key changes required:
- Replace `py-clob-client` with `py-clob-client-v2` in `pyproject.toml`.
- Update `src/execution.py` `PolymarketExecutor`:
    - New options-object constructor.
    - EIP-712 domain version "1" → "2"; new contract addresses.
    - Order schema: drop `taker/expiration/nonce/feeRateBps`, add `timestamp/metadata/builder`.
    - Add USDC.e → pUSD `wrap()` call before first order.
    - Remove FastLane Atlas bundle path (sunsetting; see `docs/FUTURE.md`).
- Update `src/polymarket_wss.py` subscription message (`assets_ids` typo fix, V2 channel).
- Add `tests/test_v2_signing.py` with EIP-712 hash reference vector.

## 8. External Integrations (APIs)
- **Polymarket CLOB V2:** `https://clob.polymarket.com` (V2 endpoint). Use py-clob-client-v2.
- **Polymarket Gamma API:** Market window fetch in `src/polymarket_feed.py`.
- **RPC:** Private Alchemy/QuickNode endpoints (`POLYGON_RPC_URL` in `.env`).

## 9. Codebase Schema

```
/
├── CLAUDE.md                    # AI instructions (this file)
├── README.md                    # Project overview
├── spec.md                      # Technical specification
├── pyproject.toml               # Dependencies
├── uv.lock                      # Locked dependencies
├── .env                         # Secrets — never commit
│
├── run_backtest.py              # Backtest entry point (Phase 2 will improve)
├── run_paper.py                 # Paper trading entry point
├── dashboard.py                 # Streamlit dashboard
│
├── src/
│   ├── v3_strategy.py           # V3ProductionStrategy — THE live strategy
│   ├── strategy.py              # SignalGenerationStrategy base class
│   ├── paper_strategy.py        # PaperTradingStrategy (V3 base)
│   ├── paper_trader.py          # PaperTrader position tracker
│   ├── config.py                # TradingNodeConfig wiring
│   ├── execution.py             # PolymarketExecutor (🔴 needs V2 migration)
│   ├── pricing.py               # Binary B-S, fee curve, FeeOptimizer
│   ├── risk.py                  # RiskManager (Kelly, drawdown, heartbeat)
│   ├── market_calibration.py    # CalibrationAdjuster, EVCalculator, etc.
│   ├── mock_executor.py         # MockExecutor for backtests
│   ├── polymarket_feed.py       # Polymarket Gamma REST feed
│   ├── polymarket_wss.py        # WebSocket actor (needs V2 message format fix)
│   ├── log_engine.py            # Structured logging engine
│   └── dashboard_api.py         # File-based API for dashboard
│
├── tests/                       # Test suite
├── scripts/                     # Utility scripts
├── data/                        # Historical backtest data (CSV)
├── logs/                        # Runtime logs (gitignored in practice)
├── docs/
│   ├── FUTURE.md                # Features planned but not built
│   ├── FAIL_REPORT.md           # Audit log (HIGH item resolved in Phase 0)
│   ├── PHASE_3_ROADMAP.md
│   └── STRATEGY_EVOLUTION.md
├── history/                     # Archived plans and old logs
└── research/                    # Market research
    └── prediction_market_analysis/  # External framework (read-only; has own .git)
```
