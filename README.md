# Project Diamond: 5-Min BTC Prediction Bot (NautilusTrader)

## What this is

A 5-minute BTC up/down prediction bot for Polymarket, built on NautilusTrader. It reads Binance Futures leading indicators (OBI, CVD, funding rate, realized vol) and converts them into a binary Black-Scholes fair value, then trades when the edge clears the Polymarket taker fee barrier.

**Current status:** Paper calibration is active. The first 12-hour paper run lost
9.2% and exposed YES-side, settlement, strike, risk-state, and price-diagnostic
issues. The bot now runs conservative NO-only paper guardrails with YES in a
shadow ledger, close-price settlement protection, side-specific edge gates, and
full-suite verification. It is not live-capital ready.

## Stack

| Layer | Tech |
|-------|------|
| Framework | NautilusTrader (Python/Rust) |
| Signal data | Binance Futures WebSocket (OBI, CVD, funding, 1m bars) |
| Execution venue | Polymarket CLOB V2 (Polygon) |
| Collateral | pUSD (Polymarket USD, backed 1:1 by USDC) |
| Settlement oracle | Chainlink Data Streams (handled by Polymarket) |
| RPC | Alchemy/QuickNode private endpoints (`POLYGON_RPC_URL` in `.env`) |

## Architecture

```
Binance Futures WS          Polymarket CLOB V2
(OBI / CVD / Bar / FR)  →   (HTTP + V2 signing)
         ↓
  V3ProductionStrategy
  ├── SignalGenerationStrategy (base: OBI, CVD, vol, funding)
  │   └── PaperTradingStrategy (base: paper position tracking)
  │       └── V3ProductionStrategy (live: EMA-smoothed signals, Kelly sizing)
  ↓
  PolymarketExecutor → py-clob-client-v2 → CLOB V2
```

## Signal logic

1. **OBI** (40% weight): `(bid_vol - ask_vol) / (bid_vol + ask_vol)`, EMA-smoothed (α=0.08).
2. **CVD** (25%): 60s rolling signed trade volume, EMA-smoothed (α=0.05).
3. **Momentum** (25%): 10s BTC return, normalized by 0.1%.
4. **Funding rate** (10%): background bias.
5. **Confirmation**: at least 2-of-3 directional signals must agree.
6. **Pricing**: Binary Black-Scholes `P(S_T > K) = N(d_2)`, discount-adjusted.
7. **Edge gate**: `|FV - market_price| > dynamic_clob_fee + MIN_EDGE (4%)`.
8. **Kelly sizing**: capped at 15% of balance.
9. **No-trade zone**: final 30s of every 5-min window.
10. **Staleness panic**: halt if Binance→engine lag > 500ms.

## Phase roadmap

| Phase | Status | Goal |
|-------|--------|------|
| 0 — Truth & cleanup | ✅ Done | Delete dead code, fix FAIL_REPORT items, honest docs |
| A — Evidence logging | 🟡 In progress | Per-run manifests and actionable price-failure taxonomy |
| B — NO-only calibration | ⏳ Next | 3-4h, 12h, then 24h paper ladder with current guardrails |
| C — Shadow experiments | ⏳ Next | YES quarantine, pace-cap, and calibration-filter shadow lanes |
| D — Venue decision | ⏳ Required | Choose a compliant International CLOB or Polymarket US path |
| E — Real exec readiness | ⏳ Pending | Fill tracking, partials, cancel/reconcile, kill switch |
| F — Tiny live pilot | ⏳ Gated | Only after 10 trading days of clean paper/shadow evidence |

See [docs/PRODUCTION_READINESS_PLAN.md](docs/PRODUCTION_READINESS_PLAN.md) for
the active roadmap and [docs/FUTURE.md](docs/FUTURE.md) for deferred features.

## Commands

```bash
uv run python run_paper.py          # Paper trading (signal-only, no live orders until Phase 1 done)
uv run python run_backtest.py       # Backtest (synthetic; Phase 2 will replace with L2 replay)
uv run streamlit run dashboard.py   # Dashboard
uv run pytest tests/ -v             # Tests
pyright .                           # Type check
ruff format .                       # Format
```

## Setup

```bash
uv sync
cp .env.example .env   # fill in API keys
pyright .
uv run pytest tests/ -v
```

## Fee Handling (Polymarket CLOB V2)

Fees are fetched per token/market through the CLOB client before V3 evaluates edge. The bot uses market info fee fields when available, falling back to the token fee-rate endpoint. Edge is defined as `|FV - price| > dynamic_clob_fee + 4%` (MIN_EDGE). If fee parameters cannot be fetched, V3 skips the trade.

> **Warning**: 97% of Polymarket traders lose money (The Block, 2026). Realistic target for a profitable bot: Sharpe 1.5–3, ~1–5% monthly net of fees. Shadow validate before deploying any capital.
