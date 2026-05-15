"""V3 Production Strategy — Signal-Smoothed BTC Prediction Bot.

Key improvements over V2:
  - EMA-smoothed OBI and CVD (eliminates tick-level noise)
  - Adaptive threshold based on volatility regime
  - Signal cooldown (30s minimum between trades)
  - Proper Kelly sizing capped at 15%
  - Real strike from Polymarket market question
  - Momentum confirmation (OBI and CVD must agree)
  - Full dual-log observability (technical + thinking)
"""

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from math import log, sqrt
from typing import Deque
import time
from datetime import timedelta

from nautilus_trader.core.rust.model import AggressorSide
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.data import Bar, DataType, TradeTick
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.common.enums import LogColor
from nautilus_trader.model.objects import Price

from src.pricing import fair_value_yes, polymarket_fee, taker_adjusted_edge
from src.execution import OrderBookDiagnostic
from src.paper_strategy import PaperTradingStrategy
from src.log_engine import LogEngine, ModelState
from src.shadow_trader import ShadowLedger, ShadowPrediction
from src.strategy import SignalGenerationStrategy


# ── Signal Processing Constants ──────────────────────────────────────

# EMA smoothing factors (higher = more responsive, lower = smoother)
OBI_EMA_ALPHA = Decimal("0.08")  # ~12-tick half-life for order book imbalance
CVD_EMA_ALPHA = Decimal("0.05")  # ~20-tick half-life for cumulative volume delta
MOMENTUM_EMA_ALPHA = Decimal("0.10")  # responsive

# Signal weights
W_OBI = Decimal("0.40")
W_CVD = Decimal("0.25")
W_MOMENTUM = Decimal("0.25")
W_FUNDING = Decimal("0.10")

# Thresholds
THRESHOLD_LOW_VOL = Decimal("0.20")
THRESHOLD_HIGH_VOL = Decimal("0.12")
HIGH_VOL_CUTOFF = 0.80  # annualized vol above this = "high vol regime"

# Cooldown: minimum seconds between consecutive trades
SIGNAL_COOLDOWN_S = 30

# Risk: maximum stake as fraction of balance
MAX_STAKE_FRACTION = Decimal("0.15")

# Price safeguard: don't buy tokens above this (poor risk/reward)
MIN_TOKEN_PRICE = Decimal("0.25")
MAX_TOKEN_PRICE = Decimal("0.75")

# Minimum edge required to execute a trade
MIN_EDGE = Decimal("0.04")

# Evidence guardrails from the 2026-05-12 12h paper run. The edge here is
# already fee-adjusted by taker_adjusted_edge().
ENABLE_YES_TRADES = False
MIN_ADJUSTED_EDGE_BY_SIDE: dict[str, Decimal] = {
    "YES": Decimal("0.20"),
    "NO": Decimal("0.10"),
}

# Trade pacing and damage control.
MAX_TRADES_PER_HOUR = 6
TRADE_PACE_WINDOW_S = 3600
LOSS_STREAK_LIMIT = 2
LOSS_STREAK_PAUSE_S = 15 * 60

# Polymarket prices used for trading should be fresh or force-refreshed.
POLY_PRICE_STALENESS_NS = 3_000_000_000

# Settlement should use a BTC tick close to the market close, not an arbitrary
# later spot if the feed was stale during expiry.
SETTLEMENT_MAX_CLOSE_PRICE_AGE_S = 2.0
SETTLEMENT_FALLBACK_MAX_CLOSE_PRICE_AGE_S = 10.0
SETTLEMENT_FALLBACK_MIN_STRIKE_DISTANCE = Decimal("0.001")
SETTLEMENT_FALLBACK_MIN_STRIKE_DISTANCE_USD = Decimal("50")
SETTLEMENT_DELAY_LOG_INTERVAL_NS = 30_000_000_000

# If an Up/Down market does not publish an explicit strike, only infer it from
# the spot tick nearest market open. Market metadata often resolves after the
# boundary, so this grace covers discovery latency without using a mid-window
# spot as the settlement reference.
STRIKE_INIT_GRACE_S = 45
STRIKE_OPEN_SPOT_MAX_AGE_S = 2.0

# Avoid thousands of duplicate logs after a hard risk halt.
RISK_BLOCK_LOG_INTERVAL_NS = 300_000_000_000

# Diagnostic logging interval
DIAG_INTERVAL_S = 30


def _market_phase_label(time_left_s: float, window_age_s: float | None = None) -> str:
    """Classify where in the 5-minute market lifecycle an event occurred."""
    if time_left_s <= 30:
        return "expiry"
    if window_age_s is not None and 0 <= window_age_s <= STRIKE_INIT_GRACE_S:
        return "opening"
    if time_left_s >= 300 - STRIKE_INIT_GRACE_S:
        return "opening"
    return "active"


def _nearest_settlement_spot(
    spots: list[tuple[int, Price]],
    target_ts_s: float,
    max_age_s: float = SETTLEMENT_MAX_CLOSE_PRICE_AGE_S,
) -> tuple[Decimal | None, float | None]:
    """Return the nearest BTC spot to a market close timestamp."""
    candidate = _nearest_settlement_candidate(spots, target_ts_s)
    if candidate is None:
        return None, None
    if candidate.age_s > max_age_s:
        return None, candidate.age_s
    return candidate.price, candidate.age_s


@dataclass(frozen=True)
class SettlementCandidate:
    """Nearest captured BTC tick for a market close timestamp."""

    price: Decimal
    age_s: float
    ts_event_ns: int


def _nearest_settlement_candidate(
    spots: list[tuple[int, Price]],
    target_ts_s: float,
) -> SettlementCandidate | None:
    """Return the nearest captured BTC tick, including stale candidates."""
    if not spots:
        return None

    target_ns = int(target_ts_s * 1_000_000_000)
    best_ts, best_price = min(spots, key=lambda item: abs(item[0] - target_ns))
    age_s = abs(best_ts - target_ns) / 1_000_000_000
    return SettlementCandidate(
        price=Decimal(str(best_price)),
        age_s=age_s,
        ts_event_ns=best_ts,
    )


def _settlement_fallback_min_distance(settlement_price: Decimal) -> Decimal:
    """Minimum strike distance needed to use a slightly stale close tick."""
    return max(
        SETTLEMENT_FALLBACK_MIN_STRIKE_DISTANCE_USD,
        settlement_price.copy_abs() * SETTLEMENT_FALLBACK_MIN_STRIKE_DISTANCE,
    )


class V3ProductionStrategy(PaperTradingStrategy):
    """V3 Production Strategy with EMA-smoothed signals and full observability."""

    def __init__(
        self,
        config,
        starting_balance: Decimal = Decimal("10.0"),
        polymarket_executor=None,
        polymarket_actor=None,
        log_engine: LogEngine | None = None,
        **kwargs,
    ) -> None:
        super().__init__(
            config=config,
            starting_balance=starting_balance,
            polymarket_executor=polymarket_executor,
            **kwargs,
        )
        self.shadow = ShadowLedger(stake=Decimal("0.10"))
        self.binance_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        self.poly_actor = polymarket_actor
        self.le = log_engine or LogEngine()

        # Polymarket book cache (WSS backed)
        self._poly_books: dict[InstrumentId, OrderBook] = {}

        # Strike (K) — from Polymarket market question
        self.K: Price | None = None

        # ── Signal State ─────────────────────────────────────────
        self.trade_deltas: Deque[tuple[int, Decimal]] = deque(maxlen=10000)
        self.bar_closes: Deque[Price] = deque(maxlen=60)
        self.latest_funding_rate: Decimal = Decimal("0.0")
        self.realized_vol: float = 0.0

        # EMA-smoothed signals
        self._obi_ema: Decimal = Decimal("0.0")
        self._cvd_ema: Decimal = Decimal("0.0")
        self._momentum_ema: Decimal = Decimal("0.0")
        self._obi_raw: Decimal = Decimal("0.0")
        self._cvd_raw: Decimal = Decimal("0.0")
        self._obi_initialized: bool = False
        self._cvd_initialized: bool = False
        self._momentum_initialized: bool = False

        # Micro-momentum tracking
        self._spot_history: Deque[tuple[float, Price]] = deque(maxlen=500)
        self._settlement_spots: Deque[tuple[int, Price]] = deque(maxlen=10000)

        # Large trade detection
        self._avg_trade_size: Decimal = Decimal("0.0")
        self._trade_count: int = 0
        self._large_trade_bias: Decimal = Decimal("0.0")
        self.LARGE_TRADE_MULTIPLIER = Decimal("5.0")
        self.LARGE_TRADE_DECAY = Decimal("0.95")

        self._is_up_down: bool = False

        # ── Counters ─────────────────────────────────────────────
        self.start_time = time.time()
        self.total_signals = 0
        self.total_trades = 0
        self.trades_skipped = 0
        self._last_trade_time: float = 0.0
        self._last_diag_time: float = 0.0
        self._trade_timestamps: Deque[float] = deque(maxlen=200)
        self._loss_streak: int = 0
        self._loss_streak_pause_until: float = 0.0
        self._last_risk_block_log_ns: int = 0
        self._last_risk_block_signature: str = ""
        self._risk_block_suppressed: int = 0
        self._last_poly_price_source: str = "NONE"
        self._last_poly_price_age_s: float | None = None
        self._last_poly_price_issue: str = ""
        self._last_poly_price_detail: dict[str, object] = {}
        self._strike_window_ts: int = 0
        self._late_strike_window_ts: int = 0
        self._last_settlement_delay_log_ns: int = 0
        self._last_shadow_settlement_delay_log_ns: int = 0
        self.finite_run_deadline_ts: float | None = None

        # ── Model State (written to state.json for dashboard) ────
        self._state = ModelState()
        self._state.starting_balance = starting_balance
        self._state.balance = starting_balance
        self._state.equity = starting_balance
        self._state.engine_status = "INITIALIZING"

        # Log engine init
        self.le.technical(
            "strategy_init",
            {
                "version": "V3",
                "balance": float(starting_balance),
                "weights": {"obi": float(W_OBI), "cvd": float(W_CVD), "funding": float(W_FUNDING)},
                "thresholds": {
                    "low_vol": float(THRESHOLD_LOW_VOL),
                    "high_vol": float(THRESHOLD_HIGH_VOL),
                },
                "ema_alpha": {"obi": float(OBI_EMA_ALPHA), "cvd": float(CVD_EMA_ALPHA)},
                "cooldown_s": SIGNAL_COOLDOWN_S,
                "max_stake": float(MAX_STAKE_FRACTION),
                "guardrails": {
                    "enable_yes_trades": ENABLE_YES_TRADES,
                    "min_token_price": float(MIN_TOKEN_PRICE),
                    "max_token_price": float(MAX_TOKEN_PRICE),
                    "min_adjusted_edge": {
                        side: float(edge)
                        for side, edge in MIN_ADJUSTED_EDGE_BY_SIDE.items()
                    },
                    "max_trades_per_hour": MAX_TRADES_PER_HOUR,
                    "loss_streak_limit": LOSS_STREAK_LIMIT,
                    "loss_streak_pause_s": LOSS_STREAK_PAUSE_S,
                },
            },
        )

    # ── Lifecycle ────────────────────────────────────────────────

    def on_start(self) -> None:
        super().on_start()

        # 1. Heartbeat timer for dashboard (1s)
        self.clock.set_timer(
            name="dashboard_heartbeat",
            interval=timedelta(seconds=1),
            callback=self._on_heartbeat_timer,
        )

        # 2. Subscribe to OrderBook snapshots via MessageBus (for Polymarket WSS)
        self.msgbus.subscribe(
            topic=DataType(OrderBook).topic,
            handler=self.on_order_book,
        )

        # Subscribe to Mark Price for funding rates
        try:
            from nautilus_trader.adapters.binance.futures.types import (
                BinanceFuturesMarkPriceUpdate,
            )

            self.subscribe_data(
                data_type=DataType(BinanceFuturesMarkPriceUpdate),
                instrument_id=self.binance_id,
            )
            self.le.technical("subscription", {"type": "mark_price", "status": "ok"})
        except Exception as e:
            self.le.technical(
                "subscription",
                {"type": "mark_price", "status": "failed", "error": str(e)},
            )

        self._state.engine_status = "RUNNING"
        self.le.update_state(self._state)
        
        self.le.technical("strategy_start", {"status": "running"})
        self.log.info("V3 Strategy: started with EMA-smoothed signals")

    def on_stop(self) -> None:
        """Settle final-window predictions through the V3 ledger path."""
        self._on_settle_timer(event=None, print_scoreboard=False)
        self.log.warning(self.paper.get_scoreboard(), color=LogColor.GREEN)
        SignalGenerationStrategy.on_stop(self)
        self._state.engine_status = "STOPPED"
        self._sync_paper_state()
        self.le.update_state(self._state, force=True)
        self.le.technical("strategy_stop", {"status": "stopped"})

    def _on_heartbeat_timer(self, event) -> None:
        """Periodic heartbeat to keep dashboard alive."""
        self.le.update_state(self._state)

    # ── Data Handlers ────────────────────────────────────────────

    def on_bar(self, bar: Bar) -> None:
        """Update realized volatility from 1-min bar closes (Price objects)."""
        self.bar_closes.append(bar.close)
        if len(self.bar_closes) >= 2:
            closes = [float(p) for p in list(self.bar_closes)]
            log_returns = [
                log(closes[i] / closes[i - 1]) for i in range(1, len(closes))
            ]
            mean_ret = sum(log_returns) / len(log_returns)
            variance = sum((r - mean_ret) ** 2 for r in log_returns) / len(log_returns)
            self.realized_vol = sqrt(variance) * sqrt(525600)

    def on_order_book(self, order_book: OrderBook) -> None:
        """Handle order book updates from Binance (OBI) and Polymarket (WSS cache)."""
        if ".POLY" in str(order_book.instrument_id):
            self._poly_books[order_book.instrument_id] = order_book
            return

        if order_book.instrument_id == self.binance_id:
            bids = order_book.bids()
            asks = order_book.asks()
            total_bid_vol = sum(
                (Decimal(str(level.size())) for level in bids), Decimal("0")
            )
            total_ask_vol = sum(
                (Decimal(str(level.size())) for level in asks), Decimal("0")
            )
            denom = total_bid_vol + total_ask_vol
            if denom > 0:
                self._obi_raw = (total_bid_vol - total_ask_vol) / denom
                if not self._obi_initialized:
                    self._obi_ema = self._obi_raw
                    self._obi_initialized = True
                else:
                    self._obi_ema = OBI_EMA_ALPHA * self._obi_raw + (Decimal("1.0") - OBI_EMA_ALPHA) * self._obi_ema
            
            self.latest_feed_ts = order_book.ts_event
            self._evaluate_v3_signal()

    def on_trade_tick(self, tick: TradeTick) -> None:
        """Update CVD and latest spot from Binance trade ticks."""
        if tick.instrument_id == self.binance_id:
            self.latest_spot = tick.price
            self._state.btc_price = Decimal(str(self.latest_spot))
            self.latest_feed_ts = tick.ts_event
            self._settlement_spots.append((tick.ts_event, self.latest_spot))
            
            if self._is_up_down and self.K is None and self._current_window:
                self._initialize_up_down_strike_from_open_spot(proactive=True)

            size = Decimal(str(tick.size))
            side = Decimal("1") if tick.aggressor_side == AggressorSide.BUYER else Decimal("-1")
            self.trade_deltas.append((tick.ts_event, side * size))

            # 1. Micro-momentum tracking
            self._spot_history.append((time.time(), self.latest_spot))

            # 2. Large trade detection
            self._trade_count += 1
            self._avg_trade_size = (
                self._avg_trade_size * Decimal(str(self._trade_count - 1)) + size
            ) / Decimal(str(self._trade_count))

            if (
                self._trade_count > 100
                and size > self._avg_trade_size * self.LARGE_TRADE_MULTIPLIER
            ):
                direction = Decimal("1.0") if tick.aggressor_side == AggressorSide.BUYER else Decimal("-1.0")
                magnitude = min(
                    Decimal("1.0"), size / (self._avg_trade_size * self.LARGE_TRADE_MULTIPLIER * Decimal("2"))
                )
                self._large_trade_bias += direction * magnitude
                self._large_trade_bias = max(Decimal("-1.0"), min(Decimal("1.0"), self._large_trade_bias))

            # Decay bias
            self._large_trade_bias *= self.LARGE_TRADE_DECAY

            if self.risk_manager:
                self.risk_manager.update_heartbeat(tick.ts_event)
                self._sync_risk_state()

            self.le.update_state(self._state)

    def on_data(self, data):
        """Handle custom data types like MarkPriceUpdate for funding."""
        try:
            from nautilus_trader.adapters.binance.futures.types import (
                BinanceFuturesMarkPriceUpdate,
            )

            if isinstance(data, BinanceFuturesMarkPriceUpdate):
                self.latest_funding_rate = Decimal(str(data.funding_rate))
        except ImportError:
            pass

    # ── Signal Engine ────────────────────────────────────────────

    def _compute_momentum(self) -> Decimal:
        """10-second BTC return, normalized to [-1, 1]."""
        now = time.time()
        cutoff = now - 10.0
        # Snapshot history for iteration
        history_snapshot = list(self._spot_history)
        old_prices = [p for t, p in history_snapshot if t <= cutoff]
        if not old_prices or self.latest_spot is None:
            return Decimal("0.0")
        old_price = float(old_prices[-1])
        latest_val = float(self.latest_spot)
        ret = (latest_val - old_price) / old_price
        # Normalize: ±0.1% return maps to ±1.0
        return Decimal(str(max(-1.0, min(1.0, ret / 0.001))))

    def _compute_cvd_window(self, window_s: int) -> Decimal:
        """CVD over specified window, normalized to [-1, 1]."""
        now_ns = self.clock.timestamp_ns()
        cutoff = now_ns - (window_s * 1_000_000_000)
        total_buy = Decimal("0.0")
        total_sell = Decimal("0.0")
        # Snapshot for thread-safe iteration
        deltas_snapshot = list(self.trade_deltas)
        for ts, delta in deltas_snapshot:
            if ts >= cutoff:
                if delta > 0:
                    total_buy += delta
                else:
                    total_sell += abs(delta)
        total = total_buy + total_sell
        if total == 0:
            return Decimal("0.0")
        return (total_buy - total_sell) / total

    def _compute_cvd(self) -> Decimal:
        """CVD over rolling 1-min window, normalized to [-1, 1]."""
        return self._compute_cvd_window(60)

    def _evaluate_v3_signal(self) -> None:
        """Composite signal with EMA smoothing and adaptive thresholds."""
        if self._is_data_stale():
            return

        if self.latest_spot is None:
            self._state.engine_status = "WAITING FOR DATA"
            return

        # ── 0. Ensure strike is set ──
        if self.K is None:
            self._state.engine_status = "WAITING FOR STRIKE"
            return

        self._state.engine_status = "RUNNING"

        # ── 1. Compute raw signals and apply EMAs ────────────────
        self._cvd_raw = self._compute_cvd()
        if not self._cvd_initialized:
            self._cvd_ema = self._cvd_raw
            self._cvd_initialized = True
        else:
            self._cvd_ema = (
                CVD_EMA_ALPHA * self._cvd_raw + (Decimal("1.0") - CVD_EMA_ALPHA) * self._cvd_ema
            )

        momentum_raw = self._compute_momentum()
        if not self._momentum_initialized:
            self._momentum_ema = momentum_raw
            self._momentum_initialized = True
        else:
            self._momentum_ema = (
                MOMENTUM_EMA_ALPHA * momentum_raw
                + (Decimal("1.0") - MOMENTUM_EMA_ALPHA) * self._momentum_ema
            )

        # ── 2. Funding bias ──────────────────────────────────────
        funding_bias = Decimal(str(max(-1.0, min(1.0, -float(self.latest_funding_rate) * 10000))))

        # ── 3. Composite signal (using smoothed values) ──────────
        signal_score = (
            W_OBI * self._obi_ema
            + W_CVD * self._cvd_ema
            + W_MOMENTUM * self._momentum_ema
            + W_FUNDING * funding_bias
        )

        # Apply large trade boost
        signal_score += self._large_trade_bias * Decimal("0.15")
        signal_score = max(Decimal("-1.0"), min(Decimal("1.0"), signal_score))

        self.total_signals += 1

        # ── 4. Volatility regime → adaptive threshold ────────────
        if self.realized_vol > HIGH_VOL_CUTOFF:
            threshold = THRESHOLD_HIGH_VOL
            vol_regime = "HIGH"
        elif self.realized_vol > 0:
            threshold = THRESHOLD_LOW_VOL
            vol_regime = "NORMAL"
        else:
            threshold = THRESHOLD_LOW_VOL
            vol_regime = "WAITING"

        # ── 5. Direction and threshold check ─────────────────────
        if signal_score > threshold:
            direction = "YES"
            passes = True
        elif signal_score < -threshold:
            direction = "NO"
            passes = True
        else:
            direction = "FLAT"
            passes = False

        # ── 6. Momentum confirmation: 2 of 3 must agree ──────────
        if passes:
            indicators = [self._obi_ema, self._cvd_ema, self._momentum_ema]
            signal_dir = 1 if signal_score > 0 else -1
            agreement = sum(1 for ind in indicators if (ind > 0) == (signal_dir > 0))
            if agreement < 2:
                passes = False
                direction = "FLAT"

        # ── 7. Get live market prices for logging ────────────────
        market_yes, market_no = self._get_poly_prices()

        # ── 8. Compute fair value for dashboard ──────────────────
        now_ns = self.clock.timestamp_ns()
        now_s = now_ns / 1_000_000_000
        time_left_s = (
            max(1, self._current_window.end_ts - now_s) if self._current_window else 300
        )
        if self.K is None:
            self.log.debug("Skipping evaluation snapshot until strike is available")
            return

        fv = fair_value_yes(
            S=self.latest_spot,
            K=self.K,
            sigma=max(0.10, self.realized_vol),
            T=time_left_s / 31536000,
        )

        # ── 9. Update model state for dashboard ──────────────────
        self._state.btc_price = Decimal(str(self.latest_spot))
        self._state.strike = Decimal(str(self.K))
        self._state.time_left_s = int(time_left_s)
        self._state.obi_raw = self._obi_raw
        self._state.cvd_raw = self._cvd_raw
        self._state.obi_ema = self._obi_ema
        self._state.cvd_ema = self._cvd_ema
        self._state.funding_raw = funding_bias
        self._state.signal_score = signal_score
        self._state.signal_direction = direction
        self._state.signal_threshold = threshold
        self._state.signal_passes = passes
        self._state.realized_vol = Decimal(str(self.realized_vol))
        self._state.vol_regime = vol_regime
        self._state.fair_value_yes = Decimal(str(fv))
        self._state.fair_value_no = Decimal("1.0") - Decimal(str(fv))
        self._state.market_yes = Decimal(str(market_yes or 0.0))
        self._state.market_no = Decimal(str(market_no or 0.0))
        self._state.edge_yes = Decimal(str(fv)) - Decimal(str(market_yes or 0.5))
        self._state.edge_no = (Decimal("1.0") - Decimal(str(fv))) - Decimal(str(market_no or 0.5))
        self._state.signals_evaluated = self.total_signals
        self._state.signals_fired = self.total_trades + self.trades_skipped
        self._state.trades_skipped = self.trades_skipped
        self._state.total_trades = self.total_trades
        self._state.wins = self.paper.wins
        self._state.losses = self.paper.losses
        self._state.pending = len(self.paper.pending)
        self._state.balance = self.paper.balance
        self._state.open_stake = self.paper.open_stake
        self._state.equity = self.paper.equity
        self._state.total_pnl = self.paper.total_pnl
        total = self.paper.wins + self.paper.losses
        self._state.win_rate = Decimal(str((self.paper.wins / total * 100) if total > 0 else 0.0))
        self._state.roi_pct = (
            (self.paper.equity - self.paper.starting_balance)
            / self.paper.starting_balance
            * Decimal("100")
        )
        if self._current_window:
            self._state.market_question = self._current_window.question
            self._state.market_window_start = self._current_window.start_ts
            self._state.market_window_end = self._current_window.end_ts
        self._state.price_source = self._get_price_source()
        self._sync_risk_state()

        # New fields for V4
        self._state.momentum_ema = self._momentum_ema
        self._state.large_trade_bias = self._large_trade_bias

        self.le.update_state(self._state)

        # ── 10. Log model thinking ────────────
        self.le.thinking(
            "evaluation",
            {
                "score": signal_score,
                "obi_ema": self._obi_ema,
                "cvd_ema": self._cvd_ema,
                "momentum_ema": self._momentum_ema,
                "funding": funding_bias,
                "large_trade_bias": self._large_trade_bias,
                "vol": self.realized_vol,
                "vol_regime": vol_regime,
                "threshold": threshold,
                "direction": direction,
                "passes": passes,
                "price": float(self.latest_spot),
                "strike": float(self.K),
                "fv_yes": float(fv),
                "fv_no": float(Decimal("1.0") - Decimal(str(fv))),
                "mkt_yes": float(market_yes) if market_yes is not None else None,
                "mkt_no": float(market_no) if market_no is not None else None,
                "edge_yes": float(Decimal(str(fv)) - Decimal(str(market_yes or 0.5))),
                "edge_no": float(
                    (Decimal("1.0") - Decimal(str(fv)))
                    - Decimal(str(market_no or 0.5))
                ),
                "price_source": self._get_price_source(),
                "price_age_s": self._last_poly_price_age_s,
                "time_left": int(time_left_s),
            },
        )

        # ── 11. Periodic diagnostic ──────────────────────────────
        now = time.time()
        if now - self._last_diag_time > DIAG_INTERVAL_S:
            self.log.info(
                f"DIAG | score={signal_score:+.4f} | OBI_ema={self._obi_ema:+.4f} "
                f"CVD_ema={self._cvd_ema:+.4f} MOM_ema={self._momentum_ema:+.4f} "
                f"LTB={self._large_trade_bias:+.4f} | "
                f"K={self.K} S={self.latest_spot} | "
                f"thr={threshold:.2f} dir={direction} pass={passes}"
            )
            self._last_diag_time = now

        # ── 12. Execute if signal passes ─────────────────────────
        if passes:
            self._price_and_log(direction, signal_score)

    # ── Execution ────────────────────────────────────────────────

    def _price_and_log(self, direction: str, signal_score: Decimal) -> None:
        """V3 Pricing with full observability and proper risk controls."""

        # ── Cooldown check ───────────────────────────────────────
        now = time.time()
        if now - self._last_trade_time < SIGNAL_COOLDOWN_S:
            remaining = int(SIGNAL_COOLDOWN_S - (now - self._last_trade_time))
            self.le.thinking(
                "decision",
                {
                    "action": "COOLDOWN",
                    "reason": f"Must wait {remaining}s (cooldown={SIGNAL_COOLDOWN_S}s)",
                    "direction": direction,
                    "score": float(signal_score),
                },
            )
            return

        # ── Market window check ──────────────────────────────────
        if not self._current_window or self._current_window.closed:
            self._refresh_market_window()
            if not self._current_window:
                self.le.technical("market_window", {"status": "unavailable"})
                return

        if self.K is None:
            self.trades_skipped += 1
            self.le.thinking(
                "decision",
                {
                    "action": "SKIP",
                    "reason": "Strike unavailable for current market window",
                    "direction": direction,
                    "score": float(signal_score),
                },
            )
            self.log.info("SKIP | Strike unavailable for current market window")
            return

        if (
            self.finite_run_deadline_ts is not None
            and self._current_window.end_ts > self.finite_run_deadline_ts
        ):
            self.trades_skipped += 1
            self.le.thinking(
                "decision",
                {
                    "action": "SKIP",
                    "reason": (
                        "Market settles after finite paper run deadline; "
                        "skipping to avoid unresolved final PnL"
                    ),
                    "direction": direction,
                    "score": float(signal_score),
                    "market_end_ts": self._current_window.end_ts,
                    "run_deadline_ts": self.finite_run_deadline_ts,
                },
            )
            self.log.info("SKIP | Market settles after finite paper run deadline")
            return

        # Oracle-Lag Protection Check
        if self._is_in_no_trade_zone():
            self.log.warning("SIGNAL BLOCKED: Within 30s No-Trade Zone (Oracle Lag Protection)")
            return

        # ── Black-Scholes pricing ────────────────────────────────
        now_ns = self.clock.timestamp_ns()
        now_s = now_ns / 1_000_000_000
        time_left_s = max(1, self._current_window.end_ts - now_s)
        market_phase = _market_phase_label(time_left_s, self._current_window_age_s())
        vol = max(0.10, self.realized_vol)

        fv_yes = fair_value_yes(
            S=self.latest_spot, K=self.K, sigma=vol, T=time_left_s / 31536000
        )

        # ── Get executable Polymarket price for the side we would buy ─
        target_market, market_yes, market_no = self._get_executable_poly_prices_decimal(
            direction=direction,
            force_refresh=True,
        )
        source = self._get_price_source()

        if target_market is None or market_yes is None or market_no is None:
            if self.executor:
                price_issue = self._last_poly_price_issue or "unknown"
                reason = f"Polymarket prices unavailable ({market_phase})"
                self.trades_skipped += 1
                self.le.thinking(
                    "decision",
                    {
                        "action": "SKIP",
                        "reason": reason,
                        "direction": direction,
                        "score": float(signal_score),
                        "source": source,
                        "price_issue": price_issue,
                        "price_detail": self._last_poly_price_detail,
                        "fv": float(fv_yes),
                        "market_phase": market_phase,
                        "time_left": int(time_left_s),
                    },
                )
                self.le.technical(
                    "price_lookup",
                    {
                        "status": "failed",
                        "source": source,
                        "direction": direction,
                        "price_issue": price_issue,
                        "price_detail": self._last_poly_price_detail,
                        "market_phase": market_phase,
                        "time_left": int(time_left_s),
                    },
                )
                self.log.info(f"SKIP | {reason}")
                return

            market_yes = Decimal(str(fv_yes)).quantize(Decimal("0.01"))
            market_no = (Decimal("1.0") - market_yes).quantize(Decimal("0.01"))
            source = "SYNTH"
            target_market = market_yes if direction == "YES" else market_no

        assert target_market is not None

        # ── Edge calculation ─────────────────────────────────────
        if direction == "YES":
            target_fv = Decimal(str(fv_yes))
            token_id = self._current_window.yes_token_id
        else:
            target_fv = Decimal("1.0") - Decimal(str(fv_yes))
            token_id = self._current_window.no_token_id

        fee_params = None
        if self.executor:
            fee_params = self.executor.get_fee_parameters(
                token_id=token_id,
                condition_id=self._current_window.condition_id,
            )

        if fee_params is None:
            self.trades_skipped += 1
            self.le.thinking(
                "decision",
                {
                    "action": "SKIP",
                    "reason": "Fee parameters unavailable",
                    "direction": direction,
                    "score": float(signal_score),
                    "source": source,
                    "target_price": float(target_market),
                },
            )
            self.le.technical(
                "fee_lookup",
                {"status": "failed", "token_id": token_id, "source": source},
            )
            return

        fee_per_share = Decimal(
            str(
                float(
                    polymarket_fee(
                        target_market,
                        fee_rate=fee_params.fee_rate,
                        fee_exponent=fee_params.fee_exponent,
                    )
                )
            )
        )

        adj_edge = taker_adjusted_edge(
            fv=target_fv,
            market_price=target_market,
            min_edge=float(MIN_EDGE),
            fee_rate=fee_params.fee_rate,
            fee_exponent=fee_params.fee_exponent,
        )

        self.log.warning(
            f"SIGNAL {direction} | score={signal_score:+.4f} | FV={target_fv:.4f} "
            f"Mkt={target_market:.2f} | fee={fee_per_share:.4f} "
            f"adj_edge={adj_edge:+.4f} | src={source}/{fee_params.source}",
            color=LogColor.YELLOW,
        )

        # ── Decision reasoning ───────────────────────────────────
        funding_bias = Decimal(
            str(max(-1.0, min(1.0, -float(self.latest_funding_rate) * 10000)))
        )
        spot_for_log = float(self.latest_spot) if self.latest_spot is not None else 0.0
        strike_for_log = float(self.K) if self.K is not None else 0.0
        reasoning = {
            "direction": direction,
            "score": float(signal_score),
            "threshold": float(self._state.signal_threshold),
            "fv": float(target_fv),
            "target_price": float(target_market),
            "edge": float(adj_edge),
            "fee": float(fee_per_share),
            "fee_rate": float(fee_params.fee_rate),
            "fee_exponent": float(fee_params.fee_exponent),
            "fee_source": fee_params.source,
            "source": source,
            "btc_price": spot_for_log,
            "strike": strike_for_log,
            "market_yes": float(market_yes),
            "market_no": float(market_no),
            "obi_ema": float(self._obi_ema),
            "cvd_ema": float(self._cvd_ema),
            "momentum_ema": float(self._momentum_ema),
            "funding_bias": float(funding_bias),
            "large_trade_bias": float(self._large_trade_bias),
            "vol": round(vol, 6),
            "time_left": int(time_left_s),
            "market_phase": market_phase,
            "balance": float(self.paper.balance),
            "price_age_s": self._last_poly_price_age_s,
            "loss_streak": self._loss_streak,
        }
        required_adj_edge = MIN_ADJUSTED_EDGE_BY_SIDE.get(direction, Decimal("0.10"))
        reasoning["required_adjusted_edge"] = float(required_adj_edge)

        # ── Gate 1: YES quarantine until it earns its way back ───
        if direction == "YES" and not ENABLE_YES_TRADES:
            shadow_status = self._maybe_record_shadow_trade(
                direction=direction,
                signal_score=signal_score,
                target_fv=target_fv,
                market_yes=market_yes,
                market_no=market_no,
                target_market=target_market,
                adj_edge=adj_edge,
                fee_per_share=fee_per_share,
                time_left_s=time_left_s,
                source=source,
                required_adj_edge=required_adj_edge,
            )
            reasoning["action"] = "SKIP"
            reasoning["reason"] = (
                "YES side quarantined after 2026-05-12 paper run "
                "(3W/15L); shadow only until recalibrated"
            )
            reasoning["shadow_status"] = shadow_status
            self.trades_skipped += 1
            self.le.thinking("decision", reasoning)
            self.log.info("SKIP | YES side quarantined for calibration")
            return

        # ── Gate 2: Price band (avoid longshot/favorite traps) ───
        if target_market < MIN_TOKEN_PRICE or target_market >= MAX_TOKEN_PRICE:
            reasoning["action"] = "SKIP"
            reasoning["reason"] = (
                f"Price {target_market:.2f} outside "
                f"{MIN_TOKEN_PRICE:.2f}-{MAX_TOKEN_PRICE:.2f} calibration band"
            )
            self.trades_skipped += 1
            self.le.thinking("decision", reasoning)
            self.log.info(f"SKIP | Price {target_market:.2f} outside calibration band")
            return

        # ── Gate 3: Insufficient adjusted edge ───────────────────
        if adj_edge < required_adj_edge:
            reasoning["action"] = "SKIP"
            reasoning["reason"] = (
                f"{direction} signal passed, but fee-adjusted edge {adj_edge:+.4f} "
                f"is below required {required_adj_edge:+.4f} after fee {fee_per_share:.4f}"
            )
            self.trades_skipped += 1
            self.le.thinking("decision", reasoning)
            self.log.info(
                f"SKIP | Edge {adj_edge:+.4f} below required {required_adj_edge:+.4f}"
            )
            return

        # ── Gate 4: Risk manager ─────────────────────────────────
        if self.risk_manager:
            now_ns = self.clock.timestamp_ns()
            if not self.risk_manager.can_trade(now_ns):
                risk_reason = self._sync_risk_state()
                risk_status = self._state.risk_status.lower()
                detail = f": {risk_reason}" if risk_reason else ""
                reasoning["action"] = "SKIP"
                reasoning["reason"] = f"Risk manager {risk_status}{detail}"
                reasoning["risk_status"] = self._state.risk_status
                reasoning["risk_reason"] = risk_reason
                self.trades_skipped += 1
                if self._should_log_risk_block(now_ns, self._state.risk_status, risk_reason):
                    reasoning["suppressed_blocks"] = self._risk_block_suppressed
                    self.le.thinking("decision", reasoning)
                    self.le.technical(
                        "risk_block",
                        {
                            "status": self._state.risk_status,
                            "reason": risk_reason,
                            "suppressed_since_last": self._risk_block_suppressed,
                        },
                    )
                    self._risk_block_suppressed = 0
                else:
                    self._risk_block_suppressed += 1
                return

        # ── Gate 5: Loss-streak pause ────────────────────────────
        if now < self._loss_streak_pause_until:
            remaining = int(self._loss_streak_pause_until - now)
            reasoning["action"] = "SKIP"
            reasoning["reason"] = (
                f"Loss-streak pause active: {self._loss_streak} losses, "
                f"{remaining}s remaining"
            )
            self.trades_skipped += 1
            self.le.thinking("decision", reasoning)
            self.log.info(f"SKIP | Loss-streak pause active ({remaining}s)")
            return

        # ── Gate 6: Trade pacing ─────────────────────────────────
        recent_trades = self._recent_trade_count(now)
        if recent_trades >= MAX_TRADES_PER_HOUR:
            reasoning["action"] = "SKIP"
            reasoning["reason"] = (
                f"Trade pace limit reached: {recent_trades}/{MAX_TRADES_PER_HOUR} "
                "trades in the last hour"
            )
            self.trades_skipped += 1
            self.le.thinking("decision", reasoning)
            self.log.info("SKIP | Trade pace limit reached")
            return

        # Kelly sizing (capped at MAX_STAKE_FRACTION)
        stake_fraction = Decimal("0.10")
        if self.risk_manager and self.risk_manager.current_balance > 0:
            if Decimal("0.01") < target_market < Decimal("0.99"):
                kelly = self.risk_manager.kelly_size(
                    win_prob=target_fv,
                    win_payout=Decimal("1.0") - target_market,
                    loss_amount=target_market,
                )
                if kelly > 0:
                    stake_fraction = min(
                        kelly / self.risk_manager.current_balance,
                        MAX_STAKE_FRACTION,
                    )

        reasoning["stake_fraction"] = float(stake_fraction)

        # Paper trade execution
        pred = self.paper.make_prediction(
            direction=direction,
            btc_spot=Decimal(str(self.latest_spot)),
            market_yes=market_yes,
            market_no=market_no,
            signal_score=float(signal_score),
            fair_value=Decimal(str(fv_yes)),
            stake_fraction=stake_fraction,
            settle_ts=self._current_window.end_ts,
            settlement_price=Decimal(str(self.K)),
        )

        if pred is None:
            # Throttle repeated attempts when PaperTrader blocks a duplicate
            # position in the same five-minute market window.
            self._last_trade_time = now
            self.trades_skipped += 1
            reasoning["action"] = "SKIP"
            reasoning["reason"] = "Paper trader rejected order"
            self.le.thinking("decision", reasoning)
            self.log.info("SKIP | Paper trader rejected order")
            return

        self.total_trades += 1
        self._last_trade_time = now
        self._trade_timestamps.append(now)
        reasoning["action"] = "TRADE"
        reasoning["reason"] = (
            f"Buying {direction} because score {signal_score:+.4f} cleared "
            f"threshold {self._state.signal_threshold:.4f} and fee-adjusted "
            f"edge {adj_edge:+.4f} remains positive after fee {fee_per_share:.4f}"
        )
        self.le.thinking("decision", reasoning)

        if pred:
            if self.risk_manager:
                self.risk_manager.update_balance(self.paper.equity)
                self._sync_risk_state()
            self.le.trade(
                {
                    "event": "open",
                    "direction": direction,
                    "btc_entry": float(pred.btc_entry),
                    "settlement_price": (
                        float(pred.settlement_price)
                        if pred.settlement_price is not None
                        else None
                    ),
                    "entry_price": float(pred.entry_price),
                    "num_tokens": float(pred.num_tokens),
                    "stake": float(pred.stake),
                    "edge": float(adj_edge),
                    "fee": float(fee_per_share),
                    "fv": float(target_fv),
                    "signal_score": float(signal_score),
                    "time_left": int(time_left_s),
                    "source": source,
                    "required_adjusted_edge": float(required_adj_edge),
                    "balance_after": float(self.paper.balance),
                    "equity_after": float(self.paper.equity),
                }
            )
            self._sync_paper_state()
            self.le.update_state(self._state, force=True)

            self._print_scoresheet(
                direction, signal_score, target_fv, adj_edge, time_left_s, source
            )

    def _maybe_record_shadow_trade(
        self,
        direction: str,
        signal_score: Decimal,
        target_fv: Decimal,
        market_yes: Decimal,
        market_no: Decimal,
        target_market: Decimal,
        adj_edge: Decimal,
        fee_per_share: Decimal,
        time_left_s: float,
        source: str,
        required_adj_edge: Decimal,
    ) -> str:
        """Record an eligible quarantined signal in the shadow ledger."""
        if direction != "YES":
            return "not_applicable"
        if self.latest_spot is None or self.K is None or not self._current_window:
            return "missing_context"
        if target_market < MIN_TOKEN_PRICE or target_market >= MAX_TOKEN_PRICE:
            return "rejected_price_band"
        if adj_edge < required_adj_edge:
            return "rejected_edge"

        pred = self.shadow.record_prediction(
            direction=direction,
            window_start=self._current_window.start_ts,
            btc_spot=Decimal(str(self.latest_spot)),
            market_yes=market_yes,
            market_no=market_no,
            signal_score=float(signal_score),
            fair_value=target_fv,
            edge=adj_edge,
            fee=fee_per_share,
            settle_ts=self._current_window.end_ts,
            settlement_price=Decimal(str(self.K)),
            source=source,
            time_left_s=int(time_left_s),
        )
        if pred is None:
            return "duplicate_window"

        self.le.trade(self._shadow_trade_event("shadow_open", pred))
        self.le.thinking(
            "shadow_decision",
            {
                "action": "SHADOW_TRADE",
                "lane": "YES_QUARANTINE",
                "direction": pred.direction,
                "score": pred.signal_score,
                "fv": float(pred.fair_value),
                "target_price": float(pred.entry_price),
                "edge": float(pred.edge),
                "fee": float(pred.fee),
                "btc_price": float(pred.btc_entry),
                "settlement_price": (
                    float(pred.settlement_price)
                    if pred.settlement_price is not None
                    else None
                ),
                "time_left": pred.time_left_s,
                "source": pred.source,
                "reason": "YES quarantine shadow entry passed price and edge gates",
            },
        )
        self.log.info(
            f"SHADOW YES | entry=${pred.entry_price:.2f} "
            f"edge={pred.edge:+.4f} | time_left={pred.time_left_s}s"
        )
        return "opened"

    # ── Market Window ────────────────────────────────────────────

    def _parse_strike_from_question(self, question: str) -> float:
        """Extract strike price from Polymarket question like 'BTC > $87,400?'"""
        import re

        match = re.search(r"\$([0-9,]+(?:\.[0-9]+)?)", question)
        if match:
            return float(match.group(1).replace(",", ""))
        return 0.0

    def _current_window_age_s(self) -> float | None:
        """Return age of the active Polymarket window in seconds."""
        if not self._current_window:
            return None
        now_s = self.clock.timestamp_ns() / 1_000_000_000
        return now_s - self._current_window.start_ts

    def _can_initialize_up_down_strike(self) -> bool:
        """Allow spot-derived Up/Down strikes only near market open."""
        age_s = self._current_window_age_s()
        return age_s is not None and 0 <= age_s <= STRIKE_INIT_GRACE_S

    def _open_spot_for_current_window(self) -> tuple[Decimal | None, float | None]:
        """Return the BTC tick closest to the current market open."""
        if not self._current_window:
            return None, None
        return _nearest_settlement_spot(
            list(self._settlement_spots),
            target_ts_s=self._current_window.start_ts,
            max_age_s=STRIKE_OPEN_SPOT_MAX_AGE_S,
        )

    def _initialize_up_down_strike_from_open_spot(self, *, proactive: bool) -> bool:
        """Initialize an Up/Down strike from the BTC tick nearest market open."""
        if not self._current_window:
            return False

        age_s = self._current_window_age_s()
        open_spot, open_spot_age_s = self._open_spot_for_current_window()
        if age_s is None or not (0 <= age_s <= STRIKE_INIT_GRACE_S):
            self._log_strike_init_skip(
                reason="up_down_window_too_old",
                open_spot_age_s=open_spot_age_s,
            )
            return False

        if open_spot is None:
            self._log_strike_init_skip(
                reason="open_spot_unavailable",
                open_spot_age_s=open_spot_age_s,
            )
            return False

        self.K = Price.from_str(f"{open_spot:.2f}")
        self._strike_window_ts = self._current_window.start_ts
        verb = "Proactively initialized" if proactive else "Up/Down market detected, initializing"
        self.log.info(
            f"V3 Strategy: {verb} strike K={self.K} from open spot "
            f"(age={open_spot_age_s:.3f}s)"
        )
        self.le.technical(
            "strike_initialized",
            {
                "source": "open_spot",
                "proactive": proactive,
                "window_start": self._current_window.start_ts,
                "window_age_s": age_s,
                "open_spot_age_s": open_spot_age_s,
                "strike": float(open_spot),
            },
        )
        return True

    def _log_strike_init_skip(
        self,
        *,
        reason: str,
        open_spot_age_s: float | None = None,
    ) -> None:
        """Log once per window when we refuse an inferred Up/Down strike."""
        if not self._current_window:
            return
        window_ts = self._current_window.start_ts
        if self._late_strike_window_ts == window_ts:
            return
        self._late_strike_window_ts = window_ts
        age_s = self._current_window_age_s()
        if reason == "up_down_window_too_old":
            message = (
                "V3 Strategy: Up/Down strike unavailable and window is "
                f"{age_s:.1f}s old; waiting for next market"
            )
        else:
            age_detail = (
                f"{open_spot_age_s:.3f}s" if open_spot_age_s is not None else "none"
            )
            message = (
                "V3 Strategy: Up/Down strike unavailable because no BTC tick "
                f"near market open was captured (nearest_age={age_detail})"
            )
        self.log.warning(message)
        self.le.technical(
            "strike_init_skipped",
            {
                "reason": reason,
                "window_start": window_ts,
                "window_age_s": age_s,
                "grace_s": STRIKE_INIT_GRACE_S,
                "open_spot_max_age_s": STRIKE_OPEN_SPOT_MAX_AGE_S,
                "open_spot_age_s": open_spot_age_s,
            },
        )

    def _refresh_market_window(self) -> None:
        """Fetch current 5-min market and sync strike + WSS actor."""
        super()._refresh_market_window()
        if self._current_window:
            window_ts = self._current_window.start_ts

            # Detect market type
            self._is_up_down = "Up or Down" in self._current_window.question

            # Keep market-data subscriptions aligned even if strike inference
            # waits for a clean open tick.
            if self.poly_actor:
                asset_ids = [
                    self._current_window.yes_token_id,
                    self._current_window.no_token_id,
                ]
                self.poly_actor.set_assets(asset_ids)

            # Prune old books from cache to prevent "sticking" to dead markets
            if len(self._poly_books) > 10:
                self._poly_books.clear()

            strike_needs_refresh = window_ts != self._strike_window_ts or self.K is None
            if strike_needs_refresh:
                if window_ts != self._strike_window_ts:
                    self.K = None

                # Sync strike K once per market window. Re-pricing the strike
                # mid-window turns the binary FV into a moving target.
                strike = self._current_window.strike
                if strike == 0:
                    strike = self._parse_strike_from_question(
                        self._current_window.question
                    )

                # For Up/Down markets, if we still have no strike, initialize
                # from the spot tick nearest the market open.
                if self._is_up_down and strike == 0:
                    self._initialize_up_down_strike_from_open_spot(proactive=False)
                    return

                if strike > 0:
                    self.K = Price.from_str(f"{strike:.2f}")
                    self._strike_window_ts = window_ts

    # ── Settlement Override ──────────────────────────────────────

    def _on_settle_timer(self, event, print_scoreboard: bool = True) -> None:
        """Override settlement to log outcomes."""
        if self.latest_spot is None:
            return

        settled = []
        settlement_meta = {}
        for pred in self.paper.due_predictions():
            settlement_btc, close_age_s, settlement_source = (
                self._settlement_btc_for_prediction(pred)
            )
            if settlement_btc is None:
                self._log_settlement_delay(pred, close_age_s)
                continue

            if settlement_source == "safe_stale_close_tick":
                self._log_settlement_fallback(pred, settlement_btc, close_age_s)

            settled_pred = self.paper.settle_prediction(pred, settlement_btc)
            if settled_pred is not None:
                settled.append(settled_pred)
                settlement_meta[id(settled_pred)] = (
                    settlement_source,
                    close_age_s,
                )

        for pred in settled:
            settlement_price = pred.settlement_price or pred.btc_entry
            settlement_source, close_age_s = settlement_meta.get(
                id(pred),
                ("close_tick", None),
            )
            self._record_settlement_risk(pred.correct)
            self.le.trade(
                {
                    "event": "settle",
                    "direction": pred.direction,
                    "correct": pred.correct,
                    "btc_entry": float(pred.btc_entry),
                    "btc_exit": float(pred.btc_exit),
                    "settlement_price": float(settlement_price),
                    "entry_price": float(pred.entry_price),
                    "pnl": float(pred.pnl),
                    "settlement_source": settlement_source,
                    "close_age_s": close_age_s,
                    "balance_after": float(self.paper.balance),
                    "equity_after": float(self.paper.equity),
                }
            )

            self.le.thinking(
                "settlement",
                {
                    "direction": pred.direction,
                    "predicted": "UP" if pred.direction == "YES" else "DOWN",
                    "actual": "UP" if pred.btc_exit > settlement_price else "DOWN",
                    "correct": pred.correct,
                    "btc_move": float(pred.btc_exit - settlement_price),
                    "btc_entry_move": float(pred.btc_exit - pred.btc_entry),
                    "settlement_price": float(settlement_price),
                    "settlement_source": settlement_source,
                    "close_age_s": close_age_s,
                    "entry_price": float(pred.entry_price),
                    "pnl": float(pred.pnl),
                    "new_balance": float(self.paper.balance),
                    "new_roi": float(
                        (self.paper.equity - self.paper.starting_balance)
                        / self.paper.starting_balance
                        * 100
                    ),
                },
            )

        shadow_settled: list[ShadowPrediction] = []
        shadow_settlement_meta = {}
        for pred in self.shadow.due_predictions():
            settlement_btc, close_age_s, settlement_source = (
                self._settlement_btc_for_prediction(pred)
            )
            if settlement_btc is None:
                self._log_shadow_settlement_delay(pred, close_age_s)
                continue

            if settlement_source == "safe_stale_close_tick":
                self._log_shadow_settlement_fallback(pred, settlement_btc, close_age_s)

            settled_pred = self.shadow.settle_prediction(pred, settlement_btc)
            if settled_pred is not None:
                shadow_settled.append(settled_pred)
                shadow_settlement_meta[id(settled_pred)] = (
                    settlement_source,
                    close_age_s,
                )

        for pred in shadow_settled:
            settlement_price = pred.settlement_price or pred.btc_entry
            settlement_source, close_age_s = shadow_settlement_meta.get(
                id(pred),
                ("close_tick", None),
            )
            self.le.trade(
                self._shadow_trade_event(
                    "shadow_settle",
                    pred,
                    settlement_source=settlement_source,
                    close_age_s=close_age_s,
                )
            )
            self.le.thinking(
                "shadow_settlement",
                {
                    "lane": "YES_QUARANTINE",
                    "direction": pred.direction,
                    "predicted": "UP" if pred.direction == "YES" else "DOWN",
                    "actual": "UP" if pred.btc_exit > settlement_price else "DOWN",
                    "correct": pred.correct,
                    "btc_move": float(pred.btc_exit - settlement_price),
                    "btc_entry_move": float(pred.btc_exit - pred.btc_entry),
                    "settlement_price": float(settlement_price),
                    "settlement_source": settlement_source,
                    "close_age_s": close_age_s,
                    "entry_price": float(pred.entry_price),
                    "edge": float(pred.edge),
                    "pnl": float(pred.pnl),
                    "shadow_total_pnl": float(self.shadow.total_pnl),
                    "shadow_wins": self.shadow.wins,
                    "shadow_losses": self.shadow.losses,
                },
            )

        if self.risk_manager:
            self.risk_manager.update_balance(self.paper.equity)
            self._sync_risk_state()

        if settled:
            self._sync_paper_state()
            self.le.update_state(self._state, force=True)

        self._refresh_market_window()

        self._settle_count += 1
        if print_scoreboard and (
            self._settle_count % 10 == 0 or settled or shadow_settled
        ):
            self.log.warning(self.paper.get_scoreboard(), color=LogColor.GREEN)

    # ── Helpers ──────────────────────────────────────────────────

    def _settlement_btc_for_prediction(
        self,
        pred,
    ) -> tuple[Decimal | None, float | None, str | None]:
        """Return a BTC close price for a paper prediction if the feed is fresh enough."""
        close_ts = (
            pred.settle_ts if pred.settle_ts is not None else pred.timestamp + 300
        )
        spots = list(self._settlement_spots)
        settlement_btc, close_age_s = _nearest_settlement_spot(spots, close_ts)
        if settlement_btc is not None:
            return settlement_btc, close_age_s, "close_tick"

        candidate = _nearest_settlement_candidate(spots, close_ts)
        if candidate is not None and self._safe_stale_settlement_candidate(
            pred,
            candidate,
        ):
            return candidate.price, candidate.age_s, "safe_stale_close_tick"

        return None, close_age_s, None

    def _safe_stale_settlement_candidate(
        self,
        pred,
        candidate: SettlementCandidate | None,
    ) -> bool:
        """Allow a slightly stale close tick only when the outcome is decisive."""
        if candidate is None:
            return False
        if candidate.age_s > SETTLEMENT_FALLBACK_MAX_CLOSE_PRICE_AGE_S:
            return False

        settlement_price = pred.settlement_price or pred.btc_entry
        min_distance = _settlement_fallback_min_distance(settlement_price)
        return (candidate.price - settlement_price).copy_abs() >= min_distance

    def _shadow_trade_event(
        self,
        event: str,
        pred: ShadowPrediction,
        *,
        settlement_source: str | None = None,
        close_age_s: float | None = None,
    ) -> dict:
        """Format a shadow prediction as a trade-ledger event."""
        settlement_price = pred.settlement_price or pred.btc_entry
        data = {
            "event": event,
            "lane": "YES_QUARANTINE",
            "direction": pred.direction,
            "window_start": pred.window_start,
            "btc_entry": float(pred.btc_entry),
            "settlement_price": float(settlement_price),
            "entry_price": float(pred.entry_price),
            "num_tokens": float(pred.num_tokens),
            "stake": float(pred.stake),
            "edge": float(pred.edge),
            "fee": float(pred.fee),
            "fv": float(pred.fair_value),
            "signal_score": pred.signal_score,
            "time_left": pred.time_left_s,
            "source": pred.source,
        }
        if event == "shadow_settle":
            data.update(
                {
                    "correct": pred.correct,
                    "btc_exit": float(pred.btc_exit),
                    "pnl": float(pred.pnl),
                    "shadow_total_pnl": float(self.shadow.total_pnl),
                }
            )
            if settlement_source is not None:
                data["settlement_source"] = settlement_source
            if close_age_s is not None:
                data["close_age_s"] = close_age_s
        return data

    def _log_settlement_delay(self, pred, close_age_s: float | None) -> None:
        """Throttle logs when a prediction cannot be settled from a fresh close tick."""
        now_ns = self.clock.timestamp_ns()
        if (
            now_ns - self._last_settlement_delay_log_ns
            < SETTLEMENT_DELAY_LOG_INTERVAL_NS
        ):
            return
        self._last_settlement_delay_log_ns = now_ns

        close_ts = (
            pred.settle_ts if pred.settle_ts is not None else pred.timestamp + 300
        )
        self.log.warning(
            "SETTLEMENT DELAYED | BTC close tick unavailable or stale "
            f"for #{self.paper.predictions.index(pred) + 1}; "
            f"close_age_s={close_age_s}"
        )
        self.le.technical(
            "settlement_delayed",
            {
                "reason": "btc_close_tick_stale",
                "prediction_index": self.paper.predictions.index(pred) + 1,
                "direction": pred.direction,
                "close_ts": close_ts,
                "close_age_s": close_age_s,
                "max_close_age_s": SETTLEMENT_MAX_CLOSE_PRICE_AGE_S,
            },
        )

    def _log_settlement_fallback(
        self,
        pred,
        settlement_btc: Decimal,
        close_age_s: float | None,
    ) -> None:
        """Log a decisive settlement that used a slightly stale close tick."""
        settlement_price = pred.settlement_price or pred.btc_entry
        distance = (settlement_btc - settlement_price).copy_abs()
        min_distance = _settlement_fallback_min_distance(settlement_price)
        self.le.technical(
            "settlement_fallback",
            {
                "reason": "safe_stale_close_tick",
                "prediction_index": self.paper.predictions.index(pred) + 1,
                "direction": pred.direction,
                "close_age_s": close_age_s,
                "max_close_age_s": SETTLEMENT_MAX_CLOSE_PRICE_AGE_S,
                "fallback_max_close_age_s": SETTLEMENT_FALLBACK_MAX_CLOSE_PRICE_AGE_S,
                "settlement_price": float(settlement_price),
                "settlement_btc": float(settlement_btc),
                "distance_from_strike": float(distance),
                "min_distance_from_strike": float(min_distance),
            },
        )

    def _log_shadow_settlement_delay(
        self,
        pred: ShadowPrediction,
        close_age_s: float | None,
    ) -> None:
        """Throttle logs when a shadow prediction cannot settle from a fresh close."""
        now_ns = self.clock.timestamp_ns()
        if (
            now_ns - self._last_shadow_settlement_delay_log_ns
            < SETTLEMENT_DELAY_LOG_INTERVAL_NS
        ):
            return
        self._last_shadow_settlement_delay_log_ns = now_ns

        close_ts = (
            pred.settle_ts if pred.settle_ts is not None else pred.timestamp + 300
        )
        self.le.technical(
            "shadow_settlement_delayed",
            {
                "reason": "btc_close_tick_stale",
                "prediction_index": self.shadow.predictions.index(pred) + 1,
                "lane": "YES_QUARANTINE",
                "direction": pred.direction,
                "close_ts": close_ts,
                "close_age_s": close_age_s,
                "max_close_age_s": SETTLEMENT_MAX_CLOSE_PRICE_AGE_S,
            },
        )

    def _log_shadow_settlement_fallback(
        self,
        pred: ShadowPrediction,
        settlement_btc: Decimal,
        close_age_s: float | None,
    ) -> None:
        """Log a decisive shadow settlement that used a slightly stale close tick."""
        settlement_price = pred.settlement_price or pred.btc_entry
        distance = (settlement_btc - settlement_price).copy_abs()
        min_distance = _settlement_fallback_min_distance(settlement_price)
        self.le.technical(
            "shadow_settlement_fallback",
            {
                "reason": "safe_stale_close_tick",
                "prediction_index": self.shadow.predictions.index(pred) + 1,
                "lane": "YES_QUARANTINE",
                "direction": pred.direction,
                "close_age_s": close_age_s,
                "max_close_age_s": SETTLEMENT_MAX_CLOSE_PRICE_AGE_S,
                "fallback_max_close_age_s": SETTLEMENT_FALLBACK_MAX_CLOSE_PRICE_AGE_S,
                "settlement_price": float(settlement_price),
                "settlement_btc": float(settlement_btc),
                "distance_from_strike": float(distance),
                "min_distance_from_strike": float(min_distance),
            },
        )

    def _sync_paper_state(self) -> None:
        """Copy current paper account stats into the dashboard state."""
        self._state.total_trades = self.total_trades
        self._state.wins = self.paper.wins
        self._state.losses = self.paper.losses
        self._state.pending = len(self.paper.pending)
        self._state.balance = self.paper.balance
        self._state.open_stake = self.paper.open_stake
        self._state.equity = self.paper.equity
        self._state.total_pnl = self.paper.total_pnl
        total = self.paper.wins + self.paper.losses
        self._state.win_rate = Decimal(
            str((self.paper.wins / total * 100) if total > 0 else 0.0)
        )
        self._state.roi_pct = (
            (self.paper.equity - self.paper.starting_balance)
            / self.paper.starting_balance
            * Decimal("100")
        )
        self._sync_risk_state()

    def _sync_risk_state(self) -> str:
        """Copy risk-manager block state into the dashboard state."""
        if not self.risk_manager:
            self._state.risk_halted = False
            self._state.risk_status = "DISABLED"
            self._state.risk_reason = ""
            return ""

        reason = self.risk_manager.block_reason()
        if self.risk_manager.is_halted:
            status = "HALTED"
        elif self.risk_manager.heartbeat_stale:
            status = "PAUSED"
        else:
            status = "OK"

        self._state.risk_halted = self.risk_manager.is_blocked
        self._state.risk_status = status
        self._state.risk_reason = reason
        return reason

    def _recent_trade_count(self, now: float) -> int:
        """Count trades in the configured pacing window."""
        cutoff = now - TRADE_PACE_WINDOW_S
        while self._trade_timestamps and self._trade_timestamps[0] < cutoff:
            self._trade_timestamps.popleft()
        return len(self._trade_timestamps)

    def _record_settlement_risk(self, correct: bool) -> None:
        """Update loss-streak throttle from a settled paper prediction."""
        if correct:
            if self._loss_streak > 0:
                self.le.technical(
                    "loss_streak_reset",
                    {"previous_loss_streak": self._loss_streak},
                )
            self._loss_streak = 0
            self._loss_streak_pause_until = 0.0
            return

        self._loss_streak += 1
        if self._loss_streak >= LOSS_STREAK_LIMIT:
            pause_until = time.time() + LOSS_STREAK_PAUSE_S
            self._loss_streak_pause_until = max(
                self._loss_streak_pause_until,
                pause_until,
            )
            self.le.technical(
                "loss_streak_pause",
                {
                    "loss_streak": self._loss_streak,
                    "pause_s": LOSS_STREAK_PAUSE_S,
                },
            )

    def _should_log_risk_block(
        self,
        now_ns: int,
        status: str,
        reason: str,
    ) -> bool:
        """Throttle duplicate hard-halt/pause logs while preserving summaries."""
        signature = f"{status}:{reason}"
        signature_changed = signature != self._last_risk_block_signature
        interval_elapsed = (
            now_ns - self._last_risk_block_log_ns >= RISK_BLOCK_LOG_INTERVAL_NS
        )
        if signature_changed or interval_elapsed:
            self._last_risk_block_signature = signature
            self._last_risk_block_log_ns = now_ns
            return True
        return False

    def _get_poly_prices(
        self,
        force_refresh: bool = False,
    ) -> tuple[float | None, float | None]:
        """Get Polymarket YES/NO prices as floats (for logging)."""
        self._last_poly_price_source = "NONE"
        self._last_poly_price_age_s = None
        self._last_poly_price_issue = ""
        self._last_poly_price_detail = {}

        if not self._current_window:
            self._set_price_issue("no_market_window")
            return None, None

        yes_id = InstrumentId.from_str(f"{self._current_window.yes_token_id}.POLY")
        no_id = InstrumentId.from_str(f"{self._current_window.no_token_id}.POLY")

        now_ns = self.clock.timestamp_ns()

        if not force_refresh:
            missing_wss = []
            if yes_id not in self._poly_books:
                missing_wss.append("YES")
            if no_id not in self._poly_books:
                missing_wss.append("NO")

            if not missing_wss:
                y_book = self._poly_books[yes_id]
                n_book = self._poly_books[no_id]
                y_age_s = (now_ns - y_book.ts_last) / 1_000_000_000
                n_age_s = (now_ns - n_book.ts_last) / 1_000_000_000
                age_ns = max(now_ns - y_book.ts_last, now_ns - n_book.ts_last)

                # Check if both books have been updated recently
                if age_ns < POLY_PRICE_STALENESS_NS:
                    if y_book.best_ask_price() > 0 and n_book.best_ask_price() > 0:
                        p_yes = float(y_book.best_ask_price())
                        p_no = float(n_book.best_ask_price())
                        # Filter out empty book signals (1.0)
                        if p_yes < 1.0 and p_no < 1.0:
                            self._last_poly_price_source = "WSS"
                            self._last_poly_price_age_s = age_ns / 1_000_000_000
                            return p_yes, p_no

                        self._set_price_issue(
                            "wss_invalid_ask",
                            {
                                "yes_ask": p_yes,
                                "no_ask": p_no,
                                "yes_age_s": y_age_s,
                                "no_age_s": n_age_s,
                            },
                        )
                    else:
                        self._set_price_issue(
                            "wss_missing_ask",
                            {
                                "yes_ask": float(y_book.best_ask_price()),
                                "no_ask": float(n_book.best_ask_price()),
                                "yes_age_s": y_age_s,
                                "no_age_s": n_age_s,
                            },
                        )
                else:
                    self._set_price_issue(
                        "wss_stale",
                        {"yes_age_s": y_age_s, "no_age_s": n_age_s},
                    )
                    self.log.debug("WSS books stale - falling back to REST")
            else:
                self._set_price_issue(
                    "wss_missing_book",
                    {"missing_sides": missing_wss},
                )

        # REST fallback
        if self.executor:
            yes_diag = self.executor.get_order_book_diagnostic(
                self._current_window.yes_token_id,
                force_refresh=force_refresh,
            )
            no_diag = self.executor.get_order_book_diagnostic(
                self._current_window.no_token_id,
                force_refresh=force_refresh,
            )
            yes_book = yes_diag.snapshot if yes_diag.ok else None
            no_book = no_diag.snapshot if no_diag.ok else None
            if yes_book and no_book:
                p_yes = float(yes_book.best_ask)
                p_no = float(no_book.best_ask)
                # Filter out empty book signals (1.0)
                if p_yes < 1.0 and p_no < 1.0:
                    self._last_poly_price_source = "REST_FORCED" if force_refresh else "REST"
                    self._last_poly_price_age_s = 0.0
                    return p_yes, p_no

            self._set_price_issue(
                self._rest_price_issue(yes_diag.status, no_diag.status),
                {
                    "yes": self._book_diag_detail(yes_diag),
                    "no": self._book_diag_detail(no_diag),
                },
            )
        else:
            self._set_price_issue("no_executor")

        return None, None

    def _set_price_issue(
        self,
        issue: str,
        detail: dict[str, object] | None = None,
    ) -> None:
        """Remember the latest price lookup failure for structured logs."""
        self._last_poly_price_issue = issue
        self._last_poly_price_detail = detail or {}

    def _rest_price_issue(self, yes_status: str, no_status: str) -> str:
        """Collapse YES/NO REST statuses into one stable diagnostic label."""
        statuses = {yes_status, no_status}
        priority = [
            "api_geoblocked",
            "api_auth_error",
            "api_rate_limited",
            "api_matching_restart",
            "api_timeout",
            "api_error",
            "empty_book",
            "missing_ask",
            "invalid_ask",
        ]
        for status in priority:
            if status in statuses:
                return f"rest_{status}"
        if statuses <= {"ok", "ok_thin_bid"}:
            return "rest_invalid_combined_price"
        return "rest_unavailable"

    def _book_diag_detail(
        self,
        diagnostic: OrderBookDiagnostic,
    ) -> dict[str, object]:
        """Return JSON-safe order book diagnostic details."""
        detail: dict[str, object] = {
            "status": diagnostic.status,
            "cached": diagnostic.cached,
            "bid_levels": diagnostic.bid_levels,
            "ask_levels": diagnostic.ask_levels,
            "bid_depth": float(diagnostic.bid_depth),
            "ask_depth": float(diagnostic.ask_depth),
        }
        if diagnostic.snapshot is not None:
            detail["best_bid"] = float(diagnostic.snapshot.best_bid)
            detail["best_ask"] = float(diagnostic.snapshot.best_ask)
        if diagnostic.error:
            detail["error"] = diagnostic.error
        return detail

    def _get_poly_prices_decimal(
        self,
        force_refresh: bool = False,
    ) -> tuple[Decimal | None, Decimal | None]:
        """Get Polymarket YES/NO prices as Decimals (for execution)."""
        prices = self._get_poly_prices(force_refresh=force_refresh)
        if prices[0] is not None and prices[1] is not None:
            return Decimal(str(prices[0])), Decimal(str(prices[1]))
        return None, None

    def _get_executable_poly_prices_decimal(
        self,
        direction: str,
        force_refresh: bool = False,
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        """Return target, YES, and NO prices while allowing one-sided books.

        Trade execution only needs the ask for the token we intend to buy.
        The opposite side can be one-sided near 0/1; in that case we keep the
        target side executable and infer the opposite display price from the
        complement for paper ledger context.
        """
        self._last_poly_price_source = "NONE"
        self._last_poly_price_age_s = None
        self._last_poly_price_issue = ""
        self._last_poly_price_detail = {}

        if not self._current_window:
            self._set_price_issue("no_market_window")
            return None, None, None

        if not self.executor:
            self._set_price_issue("no_executor")
            return None, None, None

        yes_diag = self.executor.get_order_book_diagnostic(
            self._current_window.yes_token_id,
            force_refresh=force_refresh,
        )
        no_diag = self.executor.get_order_book_diagnostic(
            self._current_window.no_token_id,
            force_refresh=force_refresh,
        )
        yes_book = yes_diag.snapshot if yes_diag.ok else None
        no_book = no_diag.snapshot if no_diag.ok else None
        market_yes = yes_book.best_ask if yes_book is not None else None
        market_no = no_book.best_ask if no_book is not None else None

        detail: dict[str, object] = {
            "yes": self._book_diag_detail(yes_diag),
            "no": self._book_diag_detail(no_diag),
        }

        if direction == "YES":
            if market_yes is None:
                self._set_price_issue(
                    self._side_price_issue("yes", yes_diag.status),
                    detail,
                )
                return None, None, market_no

            if market_no is None:
                market_no = self._complement_price(market_yes)
                detail["inferred_opposite_side"] = "NO"
                self._last_poly_price_source = (
                    "REST_FORCED_PARTIAL" if force_refresh else "REST_PARTIAL"
                )
            else:
                self._last_poly_price_source = "REST_FORCED" if force_refresh else "REST"

            self._last_poly_price_detail = detail
            self._last_poly_price_age_s = 0.0
            return market_yes, market_yes, market_no

        if market_no is None:
            self._set_price_issue(
                self._side_price_issue("no", no_diag.status),
                detail,
            )
            return None, market_yes, None

        if market_yes is None:
            market_yes = self._complement_price(market_no)
            detail["inferred_opposite_side"] = "YES"
            self._last_poly_price_source = (
                "REST_FORCED_PARTIAL" if force_refresh else "REST_PARTIAL"
            )
        else:
            self._last_poly_price_source = "REST_FORCED" if force_refresh else "REST"

        self._last_poly_price_detail = detail
        self._last_poly_price_age_s = 0.0
        return market_no, market_yes, market_no

    def _side_price_issue(self, side: str, status: str) -> str:
        """Return a side-specific REST failure label for the target token."""
        return f"rest_{side}_{status}"

    def _complement_price(self, price: Decimal) -> Decimal:
        """Return a display-safe complement price for one-sided books."""
        return (Decimal("1.0") - price).quantize(Decimal("0.01"))

    def _get_price_source(self) -> str:
        """Determine what source we're getting Polymarket prices from."""
        return self._last_poly_price_source

    def _print_scoresheet(self, side, score, fv, edge, time_left, source):
        """Compact performance scoresheet."""
        uptime = int(time.time() - self.start_time)
        total = self.paper.wins + self.paper.losses
        wr = f"{self.paper.wins / total * 100:.0f}%" if total > 0 else "N/A"
        score_value = float(score)
        fv_value = float(fv)
        edge_value = float(edge)

        output = [
            "",
            "=" * 50,
            f"  V3 TRADE #{self.total_trades} | Uptime: {uptime}s | Src: {source}",
            "=" * 50,
            f"  Signal:    {side} (Score: {score_value:+.4f})",
            f"  Fair Val:  {fv_value:.4f} | Edge: {edge_value:+.4f}",
            f"  Balance:   ${self.paper.balance:.2f} | ROI: {self._state.roi_pct:+.1f}%",
            f"  Time Rem:  {int(time_left)}s",
            f"  Record:    {self.paper.wins}W-{self.paper.losses}L ({wr}) | "
            f"{self.total_trades} trades, {self.trades_skipped} skipped",
            "=" * 50,
        ]
        self.log.warning("\n".join(output), color=LogColor.GREEN)
