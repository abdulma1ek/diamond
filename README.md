# Diamond

Diamond is a paper-first trading research system for five-minute BTC prediction
markets. It watches Binance Futures microstructure, prices the active BTC
Up/Down market as a short-dated binary option, and only simulates trades when
the model edge clears venue fees and conservative guardrails.

The project is built to answer one question before any live capital is used:
can a guarded, well-instrumented strategy show durable edge across enough
paper and shadow evidence to justify a tiny live pilot?

## Status

Diamond is in paper calibration. It is not live-capital ready.

| Area | State |
| --- | --- |
| Market data | Binance Futures websocket signals plus Polymarket CLOB/Gamma reads |
| Strategy | V3ProductionStrategy with NO-only paper trades and YES shadow tracking |
| Accounting | Paper cash/equity/open-stake ledger with settlement protection |
| Observability | Streamlit dashboard, JSONL ledgers, run manifests, per-run artifacts |
| Verification | Ruff, Pyright, and pytest full suite passing |
| Live trading | Gated behind venue/compliance, reconciliation, and kill-switch work |

## Why It Exists

Five-minute prediction markets are noisy, fee-heavy, and easy to overfit. Diamond
therefore treats execution evidence as the product:

- real-time signal generation from Binance order-book imbalance, CVD, momentum,
  and funding context
- market-aware fair-value pricing using binary Black-Scholes
- dynamic Polymarket fee handling before edge evaluation
- paper-only trade simulation with explicit settlement, strike, and stale-feed
  protections
- shadow lanes for experiments that should not contaminate the paper account
- run-scoped reports so profitable samples and operational defects are both
  visible

## Architecture

```mermaid
flowchart LR
    A[Binance Futures WS] --> B[V3ProductionStrategy]
    C[Polymarket Gamma + CLOB] --> B
    B --> D[Binary Option Fair Value]
    D --> E[Fee + Edge Gate]
    E --> F[Paper Trader]
    E --> G[YES Shadow Ledger]
    F --> H[JSONL Logs + Run Manifest]
    G --> H
    H --> I[Streamlit Dashboard]
```

Core modules:

| Path | Purpose |
| --- | --- |
| `src/v3_strategy.py` | Live-path strategy logic, guardrails, settlement handling |
| `src/pricing.py` | Binary option pricing and fee-aware edge logic |
| `src/paper_trader.py` | Paper position and PnL accounting |
| `src/shadow_trader.py` | Quarantined experiment ledger |
| `src/polymarket_feed.py` | Current BTC Up/Down market discovery |
| `src/polymarket_wss.py` | Polymarket book stream actor |
| `src/run_analysis.py` | Post-run paper/shadow performance reports |
| `dashboard.py` | Local trading cockpit |
| `run_paper.py` | Paper-session entry point |

## Strategy

Diamond evaluates each active five-minute BTC Up/Down window with:

| Signal | Weight | Notes |
| --- | ---: | --- |
| Order-book imbalance | 40% | Top Binance depth pressure, EMA smoothed |
| Cumulative volume delta | 25% | 60-second signed trade flow |
| Momentum | 25% | Short-horizon BTC return |
| Funding | 10% | Background positioning bias |

The model converts the signal context into a binary option fair value and
compares that value with the executable Polymarket ask. A trade is only eligible
when the adjusted edge clears:

```text
abs(fair_value - market_price) > dynamic_clob_fee + 4%
```

Current calibration guardrails:

- YES live-paper trades are disabled and tracked in a shadow ledger only.
- NO trades require side-specific edge and a token price between 0.25 and 0.75.
- Paper trading is capped at six trades per hour.
- Two consecutive losses trigger a 15-minute pause.
- The final seconds of each market window are treated as no-trade territory.
- Stale data pauses trading and can only resume after fresh ticks return.
- Finite paper runs avoid opening trades that cannot settle before shutdown.

## Validation Snapshot

The latest guarded 90-minute validation run was clean and fully analyzable:

| Metric | Result |
| --- | ---: |
| Paper trades | 9 settled, 0 pending |
| Paper record | 7W / 2L |
| Paper PnL | +$0.48 on $10 starting balance |
| Paper ROI | +4.77% |
| Profit factor | 3.38 |
| YES shadow record | 7W / 2L |
| YES shadow PnL | +$0.18 |
| Settlement delays | 0 |
| Max stale duration | 1.00s |

This is encouraging, but it is still a small sample. The next proof step is a
longer NO-only calibration ladder: 12-hour repeat, 24-hour durability run, then
multi-day paper/shadow evidence across different market regimes.

## Roadmap

| Phase | Goal | Gate |
| --- | --- | --- |
| Evidence logging | Every run has manifest, scoped artifacts, and actionable diagnostics | Complete for current paper path |
| NO-only calibration | Prove the guarded NO lane over longer sessions | 12h and 24h clean runs |
| Shadow experiments | Test YES, higher pace, and stricter filters without touching paper PnL | 100+ settled observations |
| Venue decision | Pick a compliant live venue path before live execution work expands | Written preflight requirements |
| Execution readiness | Add fills, partials, reconciliation, restart handling, and kill switch | Dry-run reconciliation passes |
| Tiny live pilot | Minimal-capital pilot only after paper evidence is clean | 10 trading days of evidence |

## Running Locally

```bash
uv sync
cp .env.example .env
```

Fill `.env` with the required read credentials and RPC settings. Never commit
secrets.

```bash
uv run python run_paper.py --balance 10 --duration 5400
uv run streamlit run dashboard.py
uv run python scripts/analyze_paper_run.py --run-log logs/runs/<run>.log
```

Verification:

```bash
uv run ruff check .
uv run pyright src dashboard.py run_paper.py
uv run pytest tests/ -q
```

## Profit Potential

Diamond does not currently claim an expected return. The table below is only a
simple mature-state illustration: if, after long paper validation and a tiny
live pilot, the system could sustain 1%-5% monthly net returns on deployed
capital, the arithmetic would look like this.

| Deployed capital | 1% monthly | 3% monthly | 5% monthly |
| ---: | ---: | ---: | ---: |
| $1,000 | $10/mo | $30/mo | $50/mo |
| $10,000 | $100/mo | $300/mo | $500/mo |
| $50,000 | $500/mo | $1,500/mo | $2,500/mo |

Those numbers are not a forecast. They exclude taxes, liquidity limits,
slippage beyond the current model, outages, regulatory constraints, drawdowns,
and the possibility that the edge disappears. The live goal is deliberately
modest: prove durable, fee-adjusted edge first; scale only after reconciliation
and risk controls are boring.

## Safety

Diamond is a research system. It can be wrong, markets can gap, feeds can stall,
prediction-market access can be restricted by jurisdiction, and positive paper
PnL does not imply live profitability. No real-money run should be possible
without a passing live preflight, a chosen compliant venue path, and a tested
manual kill switch.
