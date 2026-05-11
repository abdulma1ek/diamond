# Project Diamond: 5-Min BTC Prediction Bot (NautilusTrader)

## What this is

A 5-minute BTC up/down prediction bot for Polymarket, built on NautilusTrader. It reads Binance Futures leading indicators (OBI, CVD, funding rate, realized vol) and converts them into a binary Black-Scholes fair value, then trades when the edge clears the Polymarket taker fee barrier.

**Current status:** Signal layer and logging are production-quality. Execution layer is undergoing V2 migration (Polymarket CLOB V2 went live 2026-04-28; V1 client no longer works in production). No live or paper trades have executed yet — zero P&L baseline.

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
| 1 — V2 migration | 🟡 In progress | py-clob-client-v2, dynamic fee lookup, pUSD preflight |
| 2 — Honest backtest | ⏳ Pending | Real L2 recorder; CLOB-replay executor with slippage |
| 3 — Shadow validation | ⏳ Pending | ≥10 days log-only; Sharpe ≥ 1.0 gate before live |
| 4 — Real exec wiring | ⏳ Pending | Nautilus exec-client lifecycle, fill tracking |
| 5 — Live pilot | ⏳ Pending | Tiny capital; two-strike auto-halt |
| 6 — MM pivot (conditional) | ⏳ Conditional | Only if Phase 3 Sharpe < 1.0 |

See [docs/FUTURE.md](docs/FUTURE.md) for features not yet built.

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
