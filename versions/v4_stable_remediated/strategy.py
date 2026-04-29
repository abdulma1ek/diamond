import json
import threading
import queue
from collections import deque
from decimal import Decimal
from math import log, sqrt
from pathlib import Path
from typing import Deque

from nautilus_trader.core.datetime import dt_to_unix_nanos
from nautilus_trader.core.rust.model import AggressorSide, BookType
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.data import (
    Bar,
    BarType,
    FundingRateUpdate,
    TradeTick,
)
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.trading.strategy import Strategy
from nautilus_trader.model.objects import Price, Quantity

from src.execution import PolymarketExecutor
from src.pricing import fair_value_yes, fair_value_no, taker_adjusted_edge
from src.risk import RiskManager


INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
BAR_TYPE = BarType.from_str("BTCUSDT-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")

# Minimum edge required to consider a trade (spec.md: 5%)
MIN_EDGE: float = 0.05

# Default order size in conditional tokens
DEFAULT_ORDER_SIZE: Quantity = Quantity.from_str("10.0")

# Staleness threshold (500ms)
STALENESS_THRESHOLD_NS: int = 500_000_000

# Oracle-Lag Protection: No-Trade Zone (last 30 seconds of 5-minute window)
NO_TRADE_ZONE_SECONDS: int = 30
MARKET_WINDOW_SECONDS: int = 300

# Log paths
LATENCY_LOG_PATH = Path("logs/latency_metrics.jsonl")
TICK_TO_TRADE_LOG_PATH = Path("logs/tick_to_trade.jsonl")


class LatencyLogger:
    """
    Asynchronous Logger for latency metrics.
    Uses a background thread to ensure O(1) non-blocking performance in the hot path.
    Strictly uses nanoseconds and avoids float math.
    """

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._queue = queue.Queue()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run_logger, daemon=True)
        self._thread.start()

    def log_latency(self, event_type: str, ts_event_ns: int, now_ns: int) -> None:
        """
        Enqueues latency data for background writing. O(1) overhead.
        """
        delta_ns = now_ns - ts_event_ns
        entry = {
            "event_type": event_type,
            "ts_event_ns": int(ts_event_ns),
            "ts_receive_ns": int(now_ns),
            "delta_ns": int(delta_ns),
        }
        self._queue.put(entry)

    def log_tick_to_trade(self, entry: dict) -> None:
        """
        Enqueues tick-to-trade data for background writing.
        """
        self._queue.put(entry)

    def _run_logger(self) -> None:
        while not self._stop_event.is_set():
            try:
                entry = self._queue.get(timeout=1.0)
                # Check if it's a TTT entry or standard latency entry
                path = TICK_TO_TRADE_LOG_PATH if "tick_to_trade_ns" in entry else self.log_path
                with open(path, "a") as f:
                    f.write(json.dumps(entry) + "\n")
                self._queue.task_done()
            except queue.Empty:
                continue
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=2.0)


class TickToTradeLogger:
    """
    Measures the path from market data 'tick' to execution 'trade'.
    """

    def __init__(self, logger: LatencyLogger) -> None:
        self.logger = logger
        self._current_tick_ns: int = 0
        self._current_event_type: str = ""

    def record_tick(self, event_type: str, now_ns: int) -> None:
        """Record the start of a processing cycle."""
        self._current_tick_ns = now_ns
        self._current_event_type = event_type

    def record_trade(self, now_ns: int, metadata: dict) -> None:
        """Record the completion of a trade placement."""
        if self._current_tick_ns == 0:
            return

        ttt_ns = now_ns - self._current_tick_ns
        entry = {
            "event_type": self._current_event_type,
            "ts_tick_ns": self._current_tick_ns,
            "ts_trade_ns": now_ns,
            "tick_to_trade_ns": ttt_ns,
        }
        entry.update(metadata)
        self.logger.log_tick_to_trade(entry)


class SignalGenerationStrategy(Strategy):
    """
    5-minute BTC prediction signal strategy.

    Composite signal from:
      - Order Book Imbalance (OBI) from L2 depth snapshots
      - Cumulative Volume Delta (CVD) from trade ticks
      - Realized volatility regime from 1-min bars
      - Funding rate as background context
    """

    def __init__(
        self,
        config,
        executor: PolymarketExecutor | None = None,
        polymarket_token_id: str | None = None,
        risk_manager: RiskManager | None = None,
    ) -> None:
        super().__init__(config=config)

        # Execution
        self.executor: PolymarketExecutor | None = executor
        self.polymarket_token_id: str | None = polymarket_token_id

        # Risk management
        self.risk_manager: RiskManager | None = risk_manager

        # Latency logging (non-blocking)
        self.latency_logger = LatencyLogger(LATENCY_LOG_PATH)
        self.ttt_logger = TickToTradeLogger(self.latency_logger)

        # Tier 1: Order Book Imbalance (Decimal for high-precision ratios)
        self.latest_obi: Decimal = Decimal("0.0")

        # Tier 1: CVD — rolling window of (timestamp_ns, signed_volume)
        # Using Decimal for volume to prevent float leaks
        self.trade_deltas: Deque[tuple[int, Decimal]] = deque(maxlen=5000)
        self.cvd_window_ns: int = 60_000_000_000  # 60 seconds

        # Tier 2: Realized volatility from 1-min bar closes (Price objects)
        self.bar_closes: Deque[Price] = deque(maxlen=10)
        self.realized_vol: float = 0.0

        # Tier 3: Funding rate (context only)
        self.latest_funding_rate: Decimal = Decimal("0.0")

        # Signal weights
        self.w_obi: Decimal = Decimal("0.60")
        self.w_cvd: Decimal = Decimal("0.30")
        self.w_funding: Decimal = Decimal("0.10")

        # Thresholds
        self.high_vol_threshold: float = 0.80  # annualized
        self.signal_threshold_low_vol: Decimal = Decimal("0.25")
        self.signal_threshold_high_vol: Decimal = Decimal("0.15")

        # Black-Scholes time parameter (5 minutes in years)
        self.T: float = 5.0 / 525600.0

        # Latest spot price from trade ticks (for pricing engine)
        self.latest_spot: Price | None = None
        self.latest_feed_ts: int = 0

    def on_start(self) -> None:
        self.log.info("SignalGenerationStrategy starting...")

        self.subscribe_order_book_at_interval(
            INSTRUMENT_ID,
            book_type=BookType.L2_MBP,
            depth=10,
            interval_ms=1000,
        )
        self.subscribe_trade_ticks(INSTRUMENT_ID)
        self.subscribe_bars(BAR_TYPE)

    def on_stop(self) -> None:
        self.log.info("SignalGenerationStrategy stopped.")
        self.latency_logger.stop()

    # ── Data Handlers ──────────────────────────────────────────────

    def on_order_book(self, order_book: OrderBook) -> None:
        now_ns = self.clock.timestamp_ns()
        self.latency_logger.log_latency("order_book", order_book.ts_event, now_ns)
        self.ttt_logger.record_tick("order_book", now_ns)

        bids = order_book.bids()
        asks = order_book.asks()
        
        # Preservation of Quantity precision using Decimal
        total_bid_vol = sum(Decimal(str(level.size())) for level in bids)
        total_ask_vol = sum(Decimal(str(level.size())) for level in asks)
        
        denom = total_bid_vol + total_ask_vol
        if denom > 0:
            self.latest_obi = (total_bid_vol - total_ask_vol) / denom
        
        self.latest_feed_ts = order_book.ts_event
        self._evaluate_composite_signal()

    def on_trade_tick(self, tick: TradeTick) -> None:
        now_ns = self.clock.timestamp_ns()
        self.latency_logger.log_latency("trade_tick", tick.ts_event, now_ns)
        self.ttt_logger.record_tick("trade_tick", now_ns)

        self.latest_spot = tick.price
        self.latest_feed_ts = tick.ts_event
        
        # Preservation of Quantity precision using Decimal
        size = Decimal(str(tick.size))
        if tick.aggressor_side == AggressorSide.BUYER:
            self.trade_deltas.append((tick.ts_event, size))
        elif tick.aggressor_side == AggressorSide.SELLER:
            self.trade_deltas.append((tick.ts_event, -size))

        if self.risk_manager:
            self.risk_manager.update_heartbeat(tick.ts_event)

    def on_bar(self, bar: Bar) -> None:
        now_ns = self.clock.timestamp_ns()
        self.latency_logger.log_latency("bar", bar.ts_event, now_ns)
        self.ttt_logger.record_tick("bar", now_ns)

        self.bar_closes.append(bar.close) # Preserving Price object
        self.latest_feed_ts = bar.ts_event
        if len(self.bar_closes) >= 2:
            self._compute_realized_vol()
        self._evaluate_composite_signal()

    def on_funding_rate(self, update: FundingRateUpdate) -> None:
        now_ns = self.clock.timestamp_ns()
        self.latency_logger.log_latency("funding_rate", update.ts_event, now_ns)

        self.latest_funding_rate = Decimal(str(update.rate))
        self.latest_feed_ts = update.ts_event

    # ── Computation ────────────────────────────────────────────────

    def _is_data_stale(self) -> bool:
        """Check if the latest data timestamp is older than the threshold. Panics if stale."""
        now_ns = self.clock.timestamp_ns()
        latency = now_ns - self.latest_feed_ts
        if latency > STALENESS_THRESHOLD_NS:
            msg = f"CRITICAL STALENESS: Latency is {latency / 1_000_000:.2f}ms > {STALENESS_THRESHOLD_NS / 1_000_000:.2f}ms"
            self.log.critical(msg)
            self.panic(msg)
            return True
        return False

    def _is_in_no_trade_zone(self) -> bool:
        """Check if we are in the last 30 seconds of the 5-minute market window."""
        now_ns = self.clock.timestamp_ns()
        seconds_into_window = (now_ns // 1_000_000_000) % MARKET_WINDOW_SECONDS
        if seconds_into_window >= (MARKET_WINDOW_SECONDS - NO_TRADE_ZONE_SECONDS):
            return True
        return False

    def _compute_cvd(self) -> Decimal:
        """CVD over the rolling window, normalized to [-1, 1]."""
        now_ns = self.clock.timestamp_ns()
        cutoff = now_ns - self.cvd_window_ns
        total_buy = Decimal("0")
        total_sell = Decimal("0")
        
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
            return Decimal("0")
        return (total_buy - total_sell) / total

    def _compute_realized_vol(self) -> None:
        """Annualized realized vol from 1-min bar closes (Price objects)."""
        # Snapshot Prices
        closes = [float(p) for p in list(self.bar_closes)]
        if len(closes) < 2:
            return
        log_returns = [log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        mean_ret = sum(log_returns) / len(log_returns)
        variance = sum((r - mean_ret) ** 2 for r in log_returns) / len(log_returns)
        self.realized_vol = sqrt(variance) * sqrt(525600)

    def _evaluate_composite_signal(self) -> None:
        """Evaluate weighted composite signal and log if threshold exceeded."""
        if self._is_data_stale():
            return

        if len(self.bar_closes) < 2:
            return

        cvd_normalized = self._compute_cvd()

        # Funding bias: positive funding → bearish, negative → bullish
        funding_bias = Decimal(str(max(-1.0, min(1.0, float(-self.latest_funding_rate) * 10000))))

        signal_score = (
            self.w_obi * self.latest_obi
            + self.w_cvd * cvd_normalized
            + self.w_funding * funding_bias
        )

        # Volatility regime determines threshold
        if self.realized_vol > self.high_vol_threshold:
            threshold = self.signal_threshold_high_vol
        else:
            threshold = self.signal_threshold_low_vol

        if abs(signal_score) > threshold:
            direction = "YES" if signal_score > 0 else "NO"
            self._price_and_log(direction, signal_score)

    def _price_and_log(self, direction: str, signal_score: Decimal) -> None:
        """Compute fair value, check edge, and optionally place order."""
        if self.latest_spot is None or self.realized_vol <= 0:
            return

        # Use current spot as K (ATM approximation)
        fv_yes = fair_value_yes(
            S=self.latest_spot,
            K=self.latest_spot,
            sigma=self.realized_vol,
            T=self.T,
        )

        # Fetch Polymarket midpoint
        market_prob: Decimal | None = None
        if self.executor and self.polymarket_token_id:
            market_prob = self.executor.get_midpoint(self.polymarket_token_id)

        if market_prob is not None:
            target_fv = fv_yes if direction == "YES" else fair_value_no(self.latest_spot, self.latest_spot, self.realized_vol)
            target_market = market_prob if direction == "YES" else Decimal("1.0") - market_prob
            
            adj_edge = taker_adjusted_edge(
                fv=target_fv,
                market_price=target_market,
                min_edge=MIN_EDGE,
            )

            self.log.info(
                f"SIGNAL: {direction} | score={signal_score:+.4f} | "
                f"fair={target_fv} mkt={target_market} adj_edge={adj_edge:+.4f}"
            )

            if adj_edge > 0:
                # Oracle-Lag Protection Check
                if self._is_in_no_trade_zone():
                    self.log.warning("SIGNAL BLOCKED: Within 30s No-Trade Zone (Oracle Lag Protection)")
                    return

                self._place_order(direction, adj_edge, target_market, fv_yes)
        else:
            self.log.warning(f"SIGNAL: {direction} | No market data from Polymarket")

    def _place_order(
        self,
        direction: str,
        adj_edge: Decimal,
        market_prob: Decimal,
        fv_yes: Price,
    ) -> None:
        """Place a limit order on Polymarket when edge is sufficient."""
        if not self.executor or not self.polymarket_token_id:
            return

        # Risk gate
        if self.risk_manager:
            now_ns = self.clock.timestamp_ns()
            if not self.risk_manager.can_trade(now_ns):
                self.log.warning("ORDER BLOCKED: risk manager halted trading")
                return

        # Kelly sizing
        win_prob = Decimal(str(fv_yes if direction == "YES" else 1.0 - float(fv_yes)))
        order_price_val = market_prob.quantize(Decimal("0.01"))
        
        if self.risk_manager:
            size_val = self.risk_manager.kelly_size(
                win_prob=win_prob,
                win_payout=Decimal("1.0") - order_price_val,
                loss_amount=order_price_val,
            )
            if size_val <= Decimal("0"):
                return
            size = Quantity.from_str(f"{size_val:.4f}")
        else:
            size = DEFAULT_ORDER_SIZE

        # Execution
        side = "BUY" if direction == "YES" else "SELL"
        price = Price.from_str(f"{order_price_val:.2f}")
        
        result = self.executor.place_limit_order(
            token_id=self.polymarket_token_id,
            side=side,
            price=price,
            size=size,
        )

        if result.success:
            now_ns = self.clock.timestamp_ns()
            self.ttt_logger.record_trade(
                now_ns=now_ns,
                metadata={
                    "side": side,
                    "price": str(price),
                    "size": str(size),
                    "adj_edge": str(adj_edge),
                }
            )
            self.log.warning(
                f"ORDER PLACED: {side} {size}@{price} | adj_edge={adj_edge:.4f}"
            )
