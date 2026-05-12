# Project Diamond Production Readiness Plan

Updated: 2026-05-12

This plan supersedes the older Phase 3 roadmap. The next milestone is not raw
speed. It is proving that the current guarded strategy has a durable edge, that
settlement/accounting are trustworthy, and that any live venue path is legal and
operationally safe.

## Current Read

The first 12-hour paper run was useful because it failed loudly:

- 39 settled trades, 14 wins, 25 losses.
- Final balance $9.08 from $10.00, ROI -9.20%.
- YES trades drove most of the loss at 3 wins and 15 losses.
- NO trades were better, but not proven.
- The run exposed sticky heartbeat risk behavior, noisy risk-block logs, weak
  price diagnostics, strike/settlement issues, and over-trading.

After the fixes, the bot is in a better calibration posture:

- YES live paper trades are quarantined; YES is shadow-only.
- NO has side-specific edge thresholds, a 0.25-0.75 price band, a 6 trades/hour
  pace cap, and a loss-streak pause.
- Settlement now uses the market strike/reference price and a BTC tick near the
  market close.
- Paper equity separates cash from open stake.
- Risk pauses now recover after heartbeat freshness returns.
- Full verification is green: ruff, pyright, and tests.

The profitable 60-minute and 15-minute follow-up runs are encouraging but not
statistically enough. Treat them as proof that the repaired machinery can win a
small sample, not proof that the strategy is ready for capital.

## Phase A - Evidence-Quality Logging

Goal: make every future paper run analyzable without guessing.

Deliverables:

- Per-run manifest written under `logs/runs/` with git commit, config, guardrail
  constants, market snapshot, fee snapshot, preflight result, and log file paths.
- Price-lookup taxonomy that separates:
  - no market window
  - missing executor
  - missing or stale WSS books
  - empty REST book
  - missing REST ask
  - invalid REST ask
  - REST/API exception, including rate-limit/geoblock/auth hints where possible
  - expiry blackout versus active-window failure
- Dashboard/backend compatibility with the richer trade and diagnostic logs.

Exit criteria:

- A short paper run produces a manifest and price failures include actionable
  categories.
- Verification passes.

## Phase B - NO-Only Calibration Ladder

Goal: test the current conservative lane before changing thresholds.

Runs:

1. 3-4 hour clean calibration run.
2. 12-hour repeat run.
3. 24-hour durability run.

Required analysis after each run:

- NO paper PnL, win rate, profit factor, edge bucket, price bucket, and
  time-left bucket.
- Skip reasons by count.
- Price-lookup failure categories by market phase.
- Staleness episodes and recovery summaries.
- Settlement delays and any pending predictions.
- Comparison against YES shadow, if shadow entries occur.

Exit criteria:

- No unresolved settlement/accounting defects.
- No sticky risk states.
- Active-window price failures are explained.
- NO paper performance remains positive across multiple sessions.

## Phase C - Shadow Experiments

Goal: learn without contaminating the paper account.

Lanes:

- YES quarantine: current YES signals that pass price/edge gates.
- NO higher-pace cap: test whether the 6/hour cap is leaving good edge on the
  table.
- NO calibration filters: apply empirical calibration/hour/longshot filters in
  shadow before making them live-paper gates.
- Optional maker/post-only lane if taker edge decays.

Exit criteria:

- At least 100 settled shadow/paper trades before parameter loosening.
- YES remains quarantined until its own shadow lane is positive across more than
  one session.

## Phase D - Venue And Compliance Decision

Goal: pick a legal live path before live execution work consumes time.

Options:

- International CLOB path: only if the operating location and account are
  allowed to place orders there. Then finish pUSD/deposit-wallet setup,
  allowance checks, user WebSocket reconciliation, and CLOB order lifecycle.
- Polymarket US path: build a separate adapter if the target market exists on
  the US platform. Do not assume international CLOB APIs, collateral, fees, or
  market availability apply.

Exit criteria:

- Written venue decision.
- Live preflight requirements are clear and testable.
- No real-money run is possible without a passing preflight.

## Phase E - Execution Readiness

Goal: make live order handling boring before risking funds.

Deliverables:

- User WebSocket fill tracking.
- Order state reconciliation across `MATCHED`, `MINED`, and `CONFIRMED`.
- Partial-fill handling.
- Cancel/reconcile on restart.
- Matching-engine restart/backoff handling.
- Manual kill switch.
- Live runbook with halt conditions and recovery steps.

Exit criteria:

- Paper/live-dry-run reconciliation confirms expected balances, orders, fills,
  and cancellations.
- Any process restart reconciles state without double-counting positions.

## Phase F - Tiny Live Pilot

Gate:

- At least 10 trading days of paper/shadow logs.
- Positive NO-only evidence across different market regimes.
- Clean live preflight.
- No unresolved settlement or reconciliation defects.
- Manual kill switch tested.

Pilot shape:

- Tiny capital only.
- Two-loss or two-strike auto-halt.
- No YES live trades.
- Daily review before any size increase.

