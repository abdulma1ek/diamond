# Project: NautilusTrader 5-Min BTC Prediction Bot (Polymarket)

## 1. Core Architecture & Philosophy
- **Framework:** NautilusTrader (Python frontend, Rust backend).
- **Concurrency:** Actor-based. NEVER use `threading` or blocking `sleep`. Rely on the Nautilus event loop.
- **Fail-Fast:** The system follows a "crash-only" design. If an invalid type is passed to the Rust core, it will panic. Validate inputs immediately.
- **Strategy:** 5-Minute High-Frequency Prediction.
    - **Signal:** Binance Futures Funding Rates, Order Book Imbalance, Cumulative Volume Delta, Realized Volatility.
    - **Execution:** Polymarket CTF (Conditional Token Framework) via Polygon Network.

## 2. Critical Coding Rules (NautilusTrader)
**Violating these rules causes immediate backend crashes.**
- **NO FLOATS FOR MONEY:** Never use raw Python `float` for prices or quantities.
    - ❌ Bad: `price = 95000.50`
    - ✅ Good: `price = Price.from_str("95000.50")` or `qty = instrument.make_qty(0.1)`
- **Type Hinting:** All method arguments and return types must be strictly typed to aid Cython compilation.
- **Config Pattern:** Use `TradingNodeConfig` objects, not dictionaries.
    - Use: `BinanceDataClientConfig`, `PolymarketLiveExecClientFactory`.
- **Symbology:**
    - Binance Perps: `InstrumentId.from_str("BTCUSDT-PERP.BINANCE")`
    - Polymarket: Uses CTF IDs. Ensure markets are loaded via `PolymarketInstrumentProvider`.

## 3. 5-Minute Prediction Specifics
- **Timeframe:** 5-minute resolution.
- **Math & Probability:**
    - Treat Polymarket prices (0.00-1.00) as probabilities.
    - **Pricing Model:** Use **Binary Option Black-Scholes** (not standard BS).
    - **Conversion:** $P(S_T > K) = N(d_2)$ (Fair Value probability).
- **Data Handling:**
    - `OrderBookDepth10` for L2 order book snapshots (OBI signal).
    - `TradeTick` for trade flow (CVD signal).
    - 1-minute `Bar` for realized volatility.
    - `FundingRateUpdate` via `subscribe_funding_rates()` for background context.
    - **Oracle:** Resolution now uses **Chainlink Data Streams** (near-instant settlement).

## 4. Bot Skills (2026 Update)
- **Oracle-Lag Arbitrage Protection:** Real-time monitoring of Chainlink Data Streams to prevent being picked off by oracle updates.
- **Dynamic Fee Modeling:** Real-time calculation of the taker fee barrier based on the current probability curve (0.44% - 3.15%).
- **Empirical Market Calibration:** `src/market_calibration.py` applies research-backed corrections to raw B-S output:
    - `CalibrationAdjuster`: Blends model FV with empirical win-rate curve (longshot bias correction, α=0.3).
    - `EVCalculator`: Selects the higher-EV side (YES vs NO) explicitly before every trade.
    - `HourlySignalFilter`: Scales signal scores by UTC-hour liquidity multiplier (0.60× – 1.12×).
    - `LongshotBiasFilter`: Requires 1.5× edge in <15% / >85% price zones.
    - **Source data:** `research/prediction_market_analysis/` (36GB Polymarket + Kalshi trade history, 29 analyses).

## 5. Preferred Workflow
1. **Plan Mode:** For complex logic changes, generate a plan first.
2. **Three-File Structure:**
    - `strategy.py`: Logic and signal generation.
    - `config.py`: Component configuration and wiring.
    - `run.py`: Entry point for `TradingNode`.
3. **Verification:** Always create a backtest using `BacktestEngine` before live deployment. Live code and backtest code MUST be identical.

## 6. Common Commands
- **Run Paper Trading:** `uv run python run_paper.py`
- **Run Backtest:** `uv run python run_backtest.py --days 30`
- **Run Dashboard:** `uv run streamlit run dashboard.py`
- **Run Tests:** `uv run pytest tests/ -v`
- **Type Check:** `pyright .` (Critical for Nautilus types)
- **Format:** `ruff format .`
- **Clean Cache:** `rm -rf .backtest_cache/`

## 7. MCP Servers (Active)
These servers are available in every session — use them:

| Server | Use it for |
|--------|-----------|
| `fetch` | Hit Binance REST (`https://fapi.binance.com`), Chainlink feeds, Polymarket REST API |
| `filesystem` | Read/write project files — logs, CSVs, backtest results (scoped to this project) |
| `git` | Diff, log, blame — inspect repo history before editing |
| `memory` | Persist signal state, market context, and findings across sessions |
| `sequential-thinking` | Multi-step reasoning for strategy analysis and debugging |
| `polymarket` | Live BTC 5-min market prices, order book, token IDs |
| `coingecko` | Live and historical BTC spot price, market dominance |
| `exa` | AI-native web search for market events and research |

## 8. External Integrations (APIs)
- **Polymarket:** Use `py-clob-client` patterns for order book fetching if not using native Nautilus adapter.
- **RPC:** Private Alchemy/QuickNode endpoints (`POLYGON_RPC_URL` in `.env`) for speed-critical submissions.
- **FastLane Atlas:** Use bundles for MEV-protected transaction submission.
- **Chainlink Data Streams:** Oracle for near-instant BTC price resolution on Polymarket.

## 9. Codebase Schema
This is the canonical folder layout. All agents must follow it.

```
/
├── CLAUDE.md                    # AI instructions — single source of truth (this file)
├── README.md                    # Project overview
├── spec.md                      # Full technical specification with math
├── pyproject.toml               # Python project & dependency config
├── uv.lock                      # Locked dependencies
├── .python-version              # Python version pin
├── .env                         # Secrets — never commit
│
├── run_backtest.py              # Backtest entry point
├── run_paper.py                 # Paper trading entry point
├── dashboard.py                 # Streamlit dashboard entry point
│
├── src/                         # Active source code (current version)
│   ├── strategy.py              # SignalGenerationStrategy — main trading logic
│   ├── config.py                # TradingNodeConfig wiring
│   ├── execution.py             # PolymarketExecutor (CLOB orders)
│   ├── pricing.py               # Binary B-S engine, polymarket_fee, FeeOptimizer
│   ├── risk.py                  # RiskManager (Kelly, drawdown, heartbeat)
│   ├── market_calibration.py    # CalibrationAdjuster, EVCalculator, HourlySignalFilter, LongshotBiasFilter
│   ├── paper_strategy.py        # PaperTradingStrategy
│   ├── paper_trader.py          # Paper trader runner
│   ├── mock_executor.py         # MockExecutor for backtests
│   ├── polymarket_feed.py       # Polymarket REST feed
│   ├── polymarket_wss.py        # WebSocket actor (PolymarketWSSActor)
│   ├── v3_strategy.py           # V3ProductionStrategy — used by run_paper.py
│   ├── log_engine.py            # Structured logging engine
│   └── dashboard_api.py         # File-based API for dashboard reads
│
├── tests/                       # Test suite
│   ├── test_strategy.py         # Strategy unit tests (must not regress)
│   ├── test_pricing.py          # Pricing engine tests
│   ├── test_risk.py             # Risk manager tests
│   ├── test_market_calibration.py
│   ├── test_paper_strategy.py
│   ├── test_wss_actor.py
│   ├── test_hft_staleness.py    # 500ms fail-fast verification (must not regress)
│   ├── latency_stress_test.py   # LatencyLogger race condition tests
│   ├── guardian_v4_integrity.py # System integrity guardrails (must not regress)
│   ├── test_harness.py
│   └── verify_env.py
│
├── scripts/                     # Utility scripts
│   └── download_data.py         # Downloads historical Binance candles
│
├── data/                        # Historical backtest data (CSV)
│   ├── btcusdt_1m_1d.csv
│   ├── btcusdt_1m_3d.csv
│   ├── btcusdt_1m_7d.csv
│   └── btcusdt_1m_30d.csv
│
├── logs/                        # Runtime logs (gitignored)
│   ├── state.json               # Bot state (resume point after crash)
│   ├── signals.jsonl            # Signal events
│   ├── trades.jsonl             # Trade records
│   ├── latency_metrics.jsonl    # LatencyLogger output
│   ├── tick_to_trade.jsonl      # TickToTradeLogger (ns precision)
│   ├── technical.jsonl          # Technical indicator snapshots
│   ├── thinking.jsonl           # Strategy reasoning trace
│   └── nautilus.log             # NautilusTrader framework log
│
├── docs/                        # Project documentation
│   ├── FAIL_REPORT.md           # Mandate audit & compliance log
│   ├── PHASE_3_ROADMAP.md       # Phase 3 goals & progress
│   ├── STRATEGY_EVOLUTION.md    # History of strategy changes
│   └── bot_performance_report.md # V2 performance baseline
│
├── meta/                        # Agent role definitions & task tracking
│   ├── current_task.json        # Shared task state (builder/guardian/archiver sync)
│   ├── builder.md               # Builder agent identity & last action
│   ├── builder_prompt.md        # Full builder agent briefing
│   ├── guardian.md              # Guardian agent identity & last action
│   ├── archiver.md              # Archiver agent identity & last action
│   ├── prompter.md              # Mission Control agent identity
│   ├── gemini.md                # Gemini agent context
│   ├── gemini_frontend_prompt.md # Gemini dashboard build prompt
│   └── revitalization_prompt.md # Strategy revitalization briefing
│
├── research/                    # Market research & analysis
│   ├── polymarket_5min.md       # Polymarket 5-min market research
│   ├── gemini_feedback_and_current_stage.md # Gemini code review
│   └── prediction_market_analysis/  # External framework (36GB dataset, read-only)
│       └── ...                  # Run: cd research/prediction_market_analysis && python main.py
│
├── history/                     # Archived plans & old logs
│   ├── phase1/                  # Phase 1 planning docs
│   ├── v2/                      # V2 spec, plans, and run logs
│   └── v4/                      # V4 transition logs
│
└── versions/                    # Versioned snapshots of src/
    ├── v3_stable/               # Last known-good V3
    ├── v4_dev/                  # V4 development snapshot
    └── v4_stable_remediated/    # V4 post-audit stable snapshot
```
