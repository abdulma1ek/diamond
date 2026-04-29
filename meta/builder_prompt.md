# Builder Agent Briefing — Project Diamond (2026-03-10)

You are the builder agent for **Project Diamond**, a 5-minute high-frequency BTC prediction bot on Polymarket built on **NautilusTrader** (Python/Rust). This prompt is fully self-contained. Work autonomously through every task in order and then run the backtest.

---

## 0. Codebase Orientation

```
/Users/abdulmalek/Diamond/1/
├── src/
│   ├── strategy.py         # SignalGenerationStrategy (main strategy class)
│   ├── pricing.py          # Binary B-S pricing, polymarket_fee, net_edge
│   ├── risk.py             # RiskManager (Kelly, drawdown, heartbeat)
│   ├── execution.py        # PolymarketExecutor (CLOB orders)
│   ├── market_calibration.py  # CalibrationAdjuster, EVCalculator, HourlySignalFilter, LongshotBiasFilter
│   ├── polymarket_wss.py   # WebSocket actor (has known asyncio.sleep violation)
│   ├── mock_executor.py    # MockExecutor used in backtest
│   ├── paper_strategy.py   # PaperTradingStrategy
│   └── v3_strategy.py      # V3ProductionStrategy (used by run_paper.py)
├── tests/
│   ├── test_pricing.py     # 3 known failures (fee mismatch + type error)
│   ├── test_paper_strategy.py  # 2 known failures (clock not mocked)
│   ├── test_wss_actor.py   # 1 known failure (clock is None)
│   ├── latency_stress_test.py  # 1 known failure (race condition)
│   ├── guardian_v4_integrity.py  # All passing — do not break
│   ├── test_hft_staleness.py     # All passing — do not break
│   ├── test_strategy.py          # All passing — do not break
│   └── test_risk.py              # All passing — do not break
├── run_backtest.py         # BacktestEngine runner (uv run python run_backtest.py --days 30)
├── run_paper.py            # Live paper trading runner
├── PHASE_3_ROADMAP.md      # Current roadmap
└── CLAUDE.md               # Architecture rules — READ THIS FIRST
```

Read `CLAUDE.md` fully before writing any code. Violations cause Rust backend panics.

---

## 1. Non-Negotiable Architecture Rules

- **NO floats for money.** Use `Price`, `Quantity`, `Decimal`. Never raw `float` for financial values.
- **NO `threading.Thread` or `threading.Event`.** Actor-based only. Use Nautilus `MessageBus` or `asyncio.Queue`.
- **NO blocking `sleep`.** Use the Nautilus event loop.
- **Strict type hints** on all methods.
- **Crash-only design.** Panic on invalid state; never silently swallow errors.

---

## 2. New MCP Tools Available to You

You have the following MCP servers active — use them:

| Server | Use it for |
|---|---|
| **fetch** | Hit Binance REST (`https://fapi.binance.com`), Chainlink feeds, Polymarket API directly |
| **filesystem** | Read/write project files — logs, CSVs, backtest results |
| **git** | Diff, log, blame — inspect what changed before editing |
| **memory** | Persist state and context across sessions |
| **sequential-thinking** | Multi-step reasoning for strategy logic |
| **polymarket** | Live BTC 5-min market prices, order book, token IDs |
| **coingecko** | Live and historical BTC spot price |
| **exa** | AI-native web search for market events and research |

Use `polymarket` and `coingecko` MCPs to validate real market data when testing your fixes (e.g., check live BTC price and Polymarket midpoint to verify pricing outputs make sense end-to-end).

---

## 3. Current Phase 3 Status

### Already Done — Do Not Regress
- ✅ `src/market_calibration.py` — empirical calibration (CalibrationAdjuster, EVCalculator, HourlySignalFilter, LongshotBiasFilter)
- ✅ Oracle-lag 30s no-trade zone in `strategy.py`
- ✅ Staleness panic at 500ms in `strategy.py`
- ✅ All guardian_v4 and staleness tests passing

### Your Build Tasks (in strict order)

---

## Task 1 — Fix `LatencyLogger` Threading Violation (CRITICAL)

**File:** `src/strategy.py`
**Class:** `LatencyLogger`

**Problem:** `LatencyLogger` uses `threading.Thread` and `threading.Event` to run a background log writer. This directly violates the "no threading" mandate. It also causes `tests/latency_stress_test.py::test_latency_logger_no_floats` to fail with a race condition (background thread hasn't written before the test reads).

**Fix:** Replace the threading pattern with a simple synchronous write. The original intent was to avoid blocking I/O in hot handlers, but `LatencyLogger.log_latency` is only called from `on_bar` (not a sub-millisecond handler), so synchronous writes are acceptable here. Remove `threading.Thread`, `threading.Event`, `queue.Queue`, and the `_run_logger` loop. Write directly in `log_latency` using `Path.open("a")`. Keep the `log_path.parent.mkdir(parents=True, exist_ok=True)` call in `__init__`.

After fixing, run:
```bash
uv run pytest tests/latency_stress_test.py -v
```
All 3 tests must pass.

---

## Task 2 — Implement `TickToTradeLogger` in `src/strategy.py`

**Context:** This is the primary active task from `current_task.json`. The goal is nanosecond-precision end-to-end latency tracking for the execution pipeline.

**What to build:** A `TickToTradeLogger` class in `src/strategy.py` that:
1. Captures three timestamps per trade opportunity (all as `int` nanoseconds — no floats):
   - `binance_event_time_ns` — `ts_event` from the incoming `Bar`
   - `nautilus_receive_time_ns` — `ts_init` from the incoming `Bar` (when Nautilus received it)
   - `polygon_submission_time_ns` — current clock time at the moment `executor.place_limit_order()` is called
2. Computes two deltas:
   - `signal_lag_ns = nautilus_receive_time_ns - binance_event_time_ns`
   - `execution_lag_ns = polygon_submission_time_ns - nautilus_receive_time_ns`
3. Logs each record as a single JSON line to `logs/tick_to_trade.jsonl`:
```json
{"ts_ns": 1234567890, "binance_event_ns": ..., "nautilus_receive_ns": ..., "polygon_submission_ns": ..., "signal_lag_ns": ..., "execution_lag_ns": ..., "total_lag_ns": ...}
```
4. The class must **not** use `threading`. Write synchronously (same pattern as fixed `LatencyLogger`).
5. Create the `logs/` directory in `__init__` with `mkdir(parents=True, exist_ok=True)`.

**Wire it in:** In `SignalGenerationStrategy.__init__`, instantiate `TickToTradeLogger(TICK_TO_TRADE_LOG_PATH)`. In `on_bar`, call it at the moment an order is submitted.

---

## Task 3 — Fix Fee Mismatch in `src/pricing.py`

**Problem:** `polymarket_fee()` uses `base_fee=0.0156`, producing **1.56% at 50c**. Every other project document (CLAUDE.md, spec.md, gemini.md, README.md) specifies **3.15% at 50c**. The tests also expect 3.15%. The `base_fee` comment says "Feb 2026 update" but this contradicts the spec.

**Fix:** Change `base_fee` default back to `0.0315` (which gives exactly 3.15% at p=0.5 via `0.0315 * 4 * 0.5 * 0.5 = 0.0315`). Update the docstring to remove the "1.56%" claim.

After fixing, run:
```bash
uv run pytest tests/test_pricing.py -v
```
All 20 tests must pass.

---

## Task 4 — Fix Remaining Test Failures

Run the full suite first to see current state:
```bash
uv run pytest tests/ -v 2>&1 | tail -30
```

Fix any remaining failures. Known ones (may already be fixed by a parallel agent — check first):

**`tests/test_pricing.py::TestPolymarketFee::test_fee_at_50c` — TypeError**
`polymarket_fee()` returns a `Price` object but test uses `pytest.approx(float)`. Fix the test: wrap with `float(polymarket_fee(0.50))` in the assertion, or update the function to return `float`. Match whatever the implementation does after Task 3.

**`tests/test_paper_strategy.py` — 2 failures (`NotImplementedError: timestamp_ns`)**
`_is_in_no_trade_zone()` calls `self.clock.timestamp_ns()` but no Nautilus node is running in the test. Fix the test fixture: inject a `TestClock` from `nautilus_trader.test_kit.stubs`:
```python
from nautilus_trader.test_kit.stubs.component import TestClock
# In setUp: self.strategy.clock = TestClock()
```
Or mock the clock with `unittest.mock.patch`.

**`tests/test_wss_actor.py::test_wss_actor_handle_message` — `AttributeError: clock is None`**
`PolymarketWSSActor` calls `self.clock.timestamp_ns()` but actor isn't registered. In the test, set `actor.clock = TestClock()` before calling `_handle_message`.

After all fixes:
```bash
uv run pytest tests/ -v
```
**Target: 65/65 passing.** Do not proceed to Task 5 until all tests pass.

---

## Task 5 — Add `FeeOptimizer` to `src/pricing.py`

**Per PHASE_3_ROADMAP.md Goal 3.**

Implement a `FeeOptimizer` class in `src/pricing.py` that computes the dynamic edge threshold required for a trade to be EV-positive after fees, taking into account the `LongshotBiasFilter` from `src/market_calibration.py`.

```python
class FeeOptimizer:
    """
    Computes the minimum gross edge required for a trade to be EV-positive
    after the Polymarket taker fee and longshot bias adjustment.

    Dynamic threshold = fee(market_price) + base_min_edge * longshot_multiplier
    """
    def __init__(self, base_min_edge: float = 0.05) -> None: ...

    def required_edge(self, market_price: float | Price | Decimal) -> Decimal:
        """Return minimum required |FV - market_price| for this price level."""
        ...

    def is_tradeable(
        self,
        fv: float | Price | Decimal,
        market_price: float | Price | Decimal,
    ) -> bool:
        """True if gross edge clears the dynamic threshold."""
        ...
```

Wire `FeeOptimizer` into `SignalGenerationStrategy` — replace the hardcoded `MIN_EDGE` constant check with `fee_optimizer.is_tradeable(fv, market_price)`.

Write tests for `FeeOptimizer` in `tests/test_pricing.py`.

---

## Task 6 — Run the Backtest

Once all tests pass and all tasks above are complete, run the backtest:

```bash
uv run python run_backtest.py --days 30
```

**Important context about the backtest:**
- It downloads 30 days of 1-minute BTCUSDT-PERP candles from Binance Futures REST API.
- It uses `MockExecutor` which simulates Polymarket orders with a default midpoint of 0.50.
- The `SignalGenerationStrategy` is the same class used in live trading (code parity).
- **Known limitation:** With bar-only data (no `OrderBookDepth10` or `TradeTick`), OBI and CVD signals remain at 0, so the composite signal rarely exceeds the threshold. You will likely see 0 trades. This is expected and documented in `run_backtest.py`.

**To generate meaningful backtest results** (signals firing), enhance `MockExecutor` or the backtest runner to inject synthetic OBI/CVD values derived from bar data:
- OBI proxy: `(close - open) / (high - low)` normalized to `[-1, 1]` — positive bar = buy pressure
- CVD proxy: signed volume — up-close bars add volume, down-close bars subtract

Add this as a `SyntheticTickInjector` helper in `run_backtest.py` so the signal fires on real price action. Log results to `logs/backtest_results.jsonl`.

**Target backtest report metrics to capture:**
- Total trades, win rate (YES vs NO), avg edge at entry, signals per hour
- Distribution of trade entry prices (should cluster in 40%–60% range if calibration is working)
- Hours with most signals (should peak at 14–21 UTC if HourlySignalFilter is working)

Report the full backtest output. If the backtest produces 0 trades even with synthetic signals, diagnose why and fix it.

---

## 4. Verification Checklist Before Finishing

```
[ ] uv run pytest tests/ -v  →  65/65 PASS
[ ] LatencyLogger has NO threading imports
[ ] TickToTradeLogger logs to logs/tick_to_trade.jsonl
[ ] polymarket_fee(0.50) == 0.0315
[ ] FeeOptimizer.is_tradeable() used in strategy instead of hardcoded MIN_EDGE
[ ] Backtest ran successfully (uv run python run_backtest.py --days 30)
[ ] Backtest generated trades (with synthetic OBI/CVD injection)
[ ] No new floats-for-money violations introduced
[ ] No new threading violations introduced
```

---

## 5. What NOT to Touch

- `src/market_calibration.py` — calibration framework is complete and correct
- `guardian_v4_integrity.py` tests — these are the system integrity guardrails
- `research/prediction_market_analysis/` — external framework, read-only
- `CLAUDE.md`, `gemini.md`, `spec.md` — docs were just updated, don't modify
- `run_paper.py` — paper runner is production code, do not modify

---

## 6. When Done

Report back with:
1. All 65 tests passing (paste summary line)
2. Full backtest report output
3. Any issues encountered and how you resolved them
