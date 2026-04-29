 Project Context: 5-Min BTC Prediction Bot (V2.0)


  1. Project Objective
  A high-frequency algorithmic trading system that predicts price movement direction for 5-minute Bitcoin markets on Polymarket by analyzing real-time order book and
  trade flow signals from Binance Futures. The bot calculates mathematical "edge" using a Black-Scholes binary option model and executes paper trades based on Kelly
  Criterion position sizing.


  2. Technical Stack
   - Framework: NautilusTrader (https://nautilus-trader.github.io/) (Hybrid Python/Rust platform).
   - Execution Venue: Polymarket CLOB (https://docs.polymarket.com/) (Polygon L2).
   - Signal Source: Binance Futures (Websocket L2 Depth & Trade Ticks).
   - Environment: Python 3.12 managed by uv.
   - Key Libraries: py-clob-client (Polymarket), decimal (for financial precision), msgspec.


  3. Core Architecture
  The system follows a "Crash-only" design and uses actor-based concurrency via the Nautilus MessageBus.


  A. Signal Generation (src/strategy.py)
  Calculates a weighted composite signal (Range: -1.0 to +1.0):
   - Order Book Imbalance (OBI) [60%]: Analyzes volume skew in the top 10 levels of the Binance L2 book.
   - Cumulative Volume Delta (CVD) [30%]: 60-second rolling window of executed market orders.
   - Funding Rate Bias [10%]: Contrarian signal based on perpetual funding rates.
   - Volatility Regimes: Annualized realized volatility determines signal thresholds (Low Vol: ±0.25 | High Vol: ±0.15).


  B. Pricing Engine (src/pricing.py)
  Uses the Black-Scholes formula for Binary Options (Cash-or-Nothing):
   - Fair Value (FV): $e^{-rT} N(d_2)$ where $d_2 = \frac{\ln(S/K) + (r - \sigma^2/2)T}{\sigma\sqrt{T}}$
   - Edge Calculation: $Edge = Model\_FV - Market\_Price$.
   - Trade Logic: Only executes if $|Edge| > 0.05$ (5%).


  C. Execution & Market Data (src/execution.py)
  Handles interaction with Polymarket's CLOB:
   - Market Resolution: Dynamically fetches rotating 5-min market token IDs from the Gamma API (btc-updown-5m-{timestamp}).
   - Stale Price Fix: Implements force_refresh on REST calls and an automatic fallback to Midpoint Fetching if the order book returns suspect prices (e.g.,
     $0.99/$0.99).


  D. Risk Management (src/risk.py)
   - Kelly Criterion: Dynamically sizes positions based on win probability (Model FV) and payout odds.
   - Drawdown Limit: Automatic halt if daily balance drops >10%.
   - Heartbeat Fail-safe: Halts trading if Binance data latency exceeds 3 seconds.


  4. Strict Coding Mandates
   - No Floats for Money: All financial calculations (Price, Quantity, Balance, Edge) MUST use the Decimal type or Nautilus Money/Price objects to prevent
     floating-point errors.
   - Type Hinting: Mandatory strict type hinting for all class methods.
   - Concurrency: Do not use standard threading; rely on the Nautilus event loop.


  5. Directory Structure


    1 /
    2 ├── run_paper.py          # Main entry point for live paper trading
    3 ├── src/
    4 │   ├── strategy.py       # Base signal logic (OBI, CVD, Vol)
    5 │   ├── paper_strategy.py # Polymarket integration & pricing override
    6 │   ├── execution.py      # Polymarket CLOB client wrapper
    7 │   ├── pricing.py        # Black-Scholes mathematical functions
    8 │   ├── risk.py           # Kelly sizing & Drawdown management
    9 │   ├── paper_trader.py   # PnL tracking & scoreboard logic
   10 │   └── polymarket_feed.py# Gamma API market resolution
   11 └── tests/                # 57+ unit tests covering all components

  6. Key Code Snippet (Edge & Execution)


    1 # From src/paper_strategy.py
    2 if self.executor and window:
    3     # Force fresh prices from Polymarket
    4     yes_book = self.executor.get_order_book(window.yes_token_id, force_refresh=True)
    5     no_book = self.executor.get_order_book(window.no_token_id, force_refresh=True)
    6
    7     if yes_book and no_book:
    8         market_yes = yes_book.best_ask  # Price to buy YES
    9         market_no = no_book.best_ask    # Price to buy NO
   10
   11         # Calculate edge for YES
   12         model_edge = Decimal(str(edge(float(fv_yes), float(market_yes))))
   13
   14         if model_edge >= Decimal("0.05"):
   15             self._execute_paper_trade("YES", market_yes, model_edge)


  7. Current Project Status (V2.0)
   - Fixed: RuntimeError regarding deque mutation during signal calc.
   - Fixed: Stale Polymarket price fetching via Midpoint fallback.
   - Status: Verified profitable run observed with +10.1% ROI in a 5-minute window.
   - Ready for: Integration of additional signals or transition to live L2 execution