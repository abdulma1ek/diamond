# Specification: 5-Minute BTC Prediction Bot (Polymarket)

## 1. Objective

Automated trading system using NautilusTrader to predict 5-minute BTC up/down outcomes on Polymarket. Uses Binance Futures leading indicators (OBI, CVD, momentum, funding) combined with a Binary Black-Scholes fair-value model to identify edges vs. the Polymarket CLOB price.

**Honest constraint:** CLOB taker fees are market/category-specific and must be fetched dynamically before edge is trusted. Shadow validate for ≥10 trading days before deploying capital, and choose a compliant venue path before any live-money work.

---

## 2. Architecture

- **Framework:** NautilusTrader (Python strategy layer, Rust execution core).
- **Concurrency:** Actor-based message passing (Nautilus MessageBus).
- **Strategy chain:** `V3ProductionStrategy → PaperTradingStrategy → SignalGenerationStrategy → Strategy`.
- **Signal source:** Binance Futures (`BTCUSDT-PERP.BINANCE`).
- **Execution venue:** Polymarket CLOB V2 (Polygon PoS).
- **Collateral:** pUSD (Polymarket USD — USDC.e wrapped via Collateral Onramp).

---

## 3. Signals

| Signal | Weight | Implementation |
|--------|--------|----------------|
| Order Book Imbalance (OBI) | 40% | `(bid_vol - ask_vol) / (bid_vol + ask_vol)`, EMA α=0.08 |
| Cumulative Volume Delta (CVD) | 25% | 60s rolling signed volume, EMA α=0.05 |
| Momentum | 25% | 10s return / 0.1%, normalized |
| Funding rate | 10% | Background bias |

Confirmation: ≥2 of (OBI, CVD, Momentum) must agree on direction before generating a signal.

---

## 4. Pricing Engine

### Step 1: Raw Fair Value
```
FairValue_Yes = e^{-rT} × N(d_2)

d_2 = (ln(S/K) + (r - σ²/2)T) / (σ√T)
```
where S = Binance spot, K = Polymarket strike, T = time to expiry, σ = 10-bar realized vol.

### Step 2: Fee-adjusted edge gate
```
adj_edge = |FV_yes - market_price| - clob_fee(market_price, market_fee_params) - MIN_EDGE

clob_fee(p) = fee_rate × (p × (1-p)) ^ fee_exponent
MIN_EDGE = 0.04  (4%)
```
Trade only if dynamic fee parameters are available and `adj_edge > 0`.

### Step 3: Kelly sizing
```
f* = (win_prob × odds - (1 - win_prob)) / odds
```
Capped at `MAX_STAKE_FRACTION = 15%` of balance.

---

## 5. Execution

- **Order type:** Limit only (via Polymarket CLOB V2).
- **Collateral:** pUSD (wrapped from USDC.e before first order).
- **Signing:** EIP-712 domain version "2"; new contract addresses (post V2 cutover 2026-04-28).

See `docs/FUTURE.md` for MEV protection (FastLane/Chainlink SVR) — not yet implemented.

---

## 6. Risk Management

- **Max drawdown:** Hard stop at 10% daily loss.
- **Staleness panic:** If Binance→engine lag > 500ms, cancel all open orders and halt.
- **No-trade zone:** Last 30s of every 5-min window (avoids settlement-window slippage).
- **Heartbeat:** Cancel all Polymarket orders if Binance WebSocket heartbeat lost > 3000ms.
- **Crash-only:** Panic on invalid state; resume from `logs/state.json`.

---

## 7. Development Roadmap

| Phase | Status | Goal |
|-------|--------|------|
| 0 — Truth & cleanup | ✅ Done | Dead code removed, FAIL_REPORT resolved, honest docs |
| A — Evidence logging | 🟡 In progress | Per-run manifests and actionable price-failure taxonomy |
| B — NO-only calibration | ⏳ Next | 3-4h, 12h, then 24h paper ladder with current guardrails |
| C — Shadow experiments | ⏳ Next | YES quarantine, pace-cap, and calibration-filter shadow lanes |
| D — Venue decision | ⏳ Required | Choose a compliant International CLOB or Polymarket US path |
| E — Real exec readiness | ⏳ Pending | Fill tracking, partial fills, cancel/reconcile, kill switch |
| F — Tiny live pilot | ⏳ Gated | Only after 10 trading days of clean paper/shadow evidence |

The active roadmap is `docs/PRODUCTION_READINESS_PLAN.md`.

---

## 8. Key Constants (`src/v3_strategy.py`)

| Constant | Value | Meaning |
|----------|-------|---------|
| `MIN_EDGE` | 0.04 | Minimum edge above dynamic CLOB fee before trading |
| `MAX_STAKE_FRACTION` | 0.15 | Kelly cap (15% of balance) |
| `STALENESS_THRESHOLD_NS` | 500_000_000 | 500ms panic threshold |
| `NO_TRADE_ZONE_SECONDS` | 30 | Blackout before window close |
| `SIGNAL_COOLDOWN_S` | 30 | Minimum time between signals |
| `OBI_WEIGHT` | 0.40 | |
| `CVD_WEIGHT` | 0.25 | |
| `MOMENTUM_WEIGHT` | 0.25 | |
| `FUNDING_WEIGHT` | 0.10 | |
