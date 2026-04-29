# Phase 2 Plan: Multi-Signal Generation & Infrastructure Update

This plan outlines the implementation of the new multi-signal architecture and necessary infrastructure updates for the 5-minute BTC prediction bot. The focus is on integrating Order Book Imbalance (OBI), Cumulative Volume Delta (CVD), Realized Volatility, and a demoted Funding Rate into the strategy.

## 1. Update Strategy Logic (`src/strategy.py`) - (Claude's Task)

- **Objective:** Implement the four data subscriptions and their respective handlers to compute the composite signal.
- **Key Changes:**
    1.  **Data Subscriptions:** Add subscriptions for `OrderBookDepth10`, `TradeTick`, `Bar` (1-min), and `BinanceFuturesMarkPriceUpdate`.
    2.  **`on_order_book_depth(self, data: OrderBookDepth)`:**
        -   Calculate OBI: `(bid_vol - ask_vol) / (bid_vol + ask_vol)`.
        -   Store OBI in a `deque` (e.g., `maxlen=X`).
    3.  **`on_trade_tick(self, data: TradeTick)`:**
        -   Calculate CVD: rolling 60s window of buyer vs seller initiated volume.
        -   Store CVD in a `deque` (e.g., `maxlen=Y`).
    4.  **`on_bar(self, data: Bar)`:**
        -   Store 1-minute `Bar` closes in a `deque` (e.g., `maxlen=10`) for Realized Volatility calculation.
        -   Calculate Realized Volatility.
        -   Determine high-vol vs low-vol regime.
    5.  **`on_data(self, data: BinanceFuturesMarkPriceUpdate)`:**
        -   Extract funding rate and store in `deque`.
        -   Compute funding bias.
    6.  **Composite Signal Computation:** Combine OBI, CVD, Funding Bias with `signal = 0.45*OBI + 0.40*CVD + 0.15*funding_bias`.
    7.  **Thresholds:** Apply vol-regime-dependent thresholds (0.20 high-vol, 0.35 low-vol).
    8.  **Logging:** Log all incoming data and the computed composite signal.

## 2. Update Entry Point (`run_phase2.py`) - (Claude's Task)

- **Objective:** Fix a bug and increase the runtime for testing.
- **Key Changes:**
    1.  Fix `node_config` → `config` bug on line 28.
    2.  Increase test runtime to 120 seconds to allow for more data ingestion and signal computation.

## 3. Update Configuration (`src/config.py`) - (Claude's Task)

- **Objective:** Optionally add strategy configuration parameters.
- **Key Changes:**
    1.  Add strategy config params for signal weights (0.45, 0.40, 0.15) and volatility thresholds (0.20, 0.35) if needed for dynamic adjustment.

## 4. Documentation Updates (`spec.md`, `gemini.md`, `phase2_plan.md`, `claude.md`) - (Gemini's Task)

- **Objective:** Reflect all changes in the project documentation.
- **Key Changes:**
    1.  `spec.md`: Update timeframe (15→5), T parameter (`5/525600`), signal section (add OBI/CVD/vol, demote funding), data sources.
    2.  `gemini.md`: Update title and 15-min references.
    3.  `phase2_plan.md`: Full rewrite reflecting this new multi-signal approach.
    4.  `claude.md`: Update title, section 3 heading/timeframe, signal descriptions, T parameter.

## 5. Verification (Claude's Task)

- **Objective:** Ensure the system functions as expected after modifications.
- **Key Steps:**
    1.  `pyright .` — type checking passes.
    2.  `ruff format .` — formatting clean.
    3.  `python run_phase2.py` for 120s — verify all 4 data streams produce logs and composite signals appear.
    4.  `tests/verify_env.py` — environment still works.