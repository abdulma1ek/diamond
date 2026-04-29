from collections import deque
from decimal import Decimal
from math import log, sqrt
from typing import Deque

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

from src.execution import PolymarketExecutor
from src.pricing import fair_value_yes, edge
from src.risk import RiskManager


INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
BAR_TYPE = BarType.from_str("BTCUSDT-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")

# Minimum edge required to consider a trade (spec.md: 5%)
MIN_EDGE: Decimal = Decimal("0.05")

# Default order size in conditional tokens
DEFAULT_ORDER_SIZE: Decimal = Decimal("10.0")


class SignalGenerationStrategy(Strategy):
    """
    5-minute BTC prediction signal strategy.

    Composite signal from:
      - Order Book Imbalance (OBI) from L2 depth snapshots
      - Cumulative Volume Delta (CVD) from trade ticks
      - Realized volatility regime from 1-min bars
      - Funding rate as background context

    When a signal fires with sufficient pricing edge (>5%),
    places a limit order on Polymarket via the executor.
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

        # Tier 1: Order Book Imbalance
        self.latest_obi: float = 0.0

        # Tier 1: CVD — rolling window of (timestamp_ns, signed_volume)
        self.trade_deltas: Deque[tuple[int, float]] = deque(maxlen=5000)
        self.cvd_window_ns: int = 60_000_000_000  # 60 seconds

        # Tier 2: Realized volatility from 1-min bar closes
        self.bar_closes: Deque[float] = deque(maxlen=10)
        self.realized_vol: float = 0.0

        # Tier 3: Funding rate (context only)
        self.latest_funding_rate: float = 0.0

        # Signal weights (Refined for better OBI dominance)
        self.w_obi: float = 0.60
        self.w_cvd: float = 0.30
        self.w_funding: float = 0.10

        # Thresholds (Refined for higher quality entries)
        self.high_vol_threshold: float = 0.80  # annualized
        self.signal_threshold_low_vol: float = 0.25
        self.signal_threshold_high_vol: float = 0.15

        # Black-Scholes time parameter (5 minutes in years)
        self.T: float = 5.0 / 525600.0

        # Latest spot price from trade ticks (for pricing engine)
        self.latest_spot: float = 0.0

    def on_start(self) -> None:
        self.log.info(
            "SignalGenerationStrategy starting — subscribing to data streams..."
        )

        # 1. L2 order book for OBI (polled at 1s interval)
        self.subscribe_order_book_at_interval(
            INSTRUMENT_ID,
            book_type=BookType.L2_MBP,
            depth=10,
            interval_ms=1000,
        )

        # 2. Trade ticks for CVD
        self.subscribe_trade_ticks(INSTRUMENT_ID)

        # 3. 1-minute bars for realized volatility
        self.subscribe_bars(BAR_TYPE)

        # 4. Funding rate subscription is currently NOT implemented in the Binance adapter
        # self.subscribe_funding_rates(INSTRUMENT_ID)

        self.log.info("Subscribed to OrderBook (1s interval), TradeTick, 1-min Bar")

    def on_stop(self) -> None:
        self.log.info("SignalGenerationStrategy stopped.")

    # ── Data Handlers ──────────────────────────────────────────────

    def on_order_book(self, order_book: OrderBook) -> None:
        bids = order_book.bids()
        asks = order_book.asks()
        total_bid_vol: float = sum(float(level.size()) for level in bids)
        total_ask_vol: float = sum(float(level.size()) for level in asks)
        denom = total_bid_vol + total_ask_vol
        if denom > 0:
            self.latest_obi = (total_bid_vol - total_ask_vol) / denom
        self._evaluate_composite_signal()

    def on_trade_tick(self, tick: TradeTick) -> None:
        self.latest_spot = float(tick.price)
        size = float(tick.size)
        if tick.aggressor_side == AggressorSide.BUYER:
            self.trade_deltas.append((tick.ts_event, size))
        elif tick.aggressor_side == AggressorSide.SELLER:
            self.trade_deltas.append((tick.ts_event, -size))

        # Feed heartbeat to risk manager on every trade tick
        if self.risk_manager:
            self.risk_manager.update_heartbeat(tick.ts_event)

    def on_bar(self, bar: Bar) -> None:
        self.bar_closes.append(float(bar.close))
        if len(self.bar_closes) >= 2:
            self._compute_realized_vol()
        self._evaluate_composite_signal()

    def on_funding_rate(self, update: FundingRateUpdate) -> None:
        self.latest_funding_rate = float(update.rate)
        self.log.info(f"Funding rate updated: {self.latest_funding_rate:.6f}")

    # ── Computation ────────────────────────────────────────────────

    def _compute_cvd(self) -> float:
        """CVD over the rolling window, normalized to [-1, 1]."""
        now_ns = self.clock.timestamp_ns()
        cutoff = now_ns - self.cvd_window_ns
        total_buy = 0.0
        total_sell = 0.0
        # Use list() to take a snapshot and avoid 'deque mutated during iteration'
        for ts, delta in list(self.trade_deltas):
            if ts >= cutoff:
                if delta > 0:
                    total_buy += delta
                else:
                    total_sell += abs(delta)
        total = total_buy + total_sell
        if total == 0:
            return 0.0
        return (total_buy - total_sell) / total

    def _compute_realized_vol(self) -> None:
        """Annualized realized vol from 1-min bar closes."""
        closes = list(self.bar_closes)
        if len(closes) < 2:
            return
        log_returns = [log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        mean_ret = sum(log_returns) / len(log_returns)
        variance = sum((r - mean_ret) ** 2 for r in log_returns) / len(log_returns)
        self.realized_vol = sqrt(variance) * sqrt(525600)

    def _evaluate_composite_signal(self) -> None:
        """Evaluate weighted composite signal and log if threshold exceeded."""
        if len(self.bar_closes) < 2:
            return  # not enough data yet

        cvd_normalized = self._compute_cvd()

        # Funding bias: positive funding → bearish, negative → bullish
        funding_bias = max(-1.0, min(1.0, -self.latest_funding_rate * 10000))

        signal_score = (
            self.w_obi * self.latest_obi
            + self.w_cvd * cvd_normalized
            + self.w_funding * funding_bias
        )

        # Volatility regime determines threshold
        if self.realized_vol > self.high_vol_threshold:
            threshold = self.signal_threshold_high_vol
            regime = "HIGH_VOL"
        else:
            threshold = self.signal_threshold_low_vol
            regime = "LOW_VOL"

        # Higher observability logging
        self.log.info(
            f"SIGNAL METRICS | score={signal_score:+.4f} | OBI={self.latest_obi:+.4f} "
            f"CVD={cvd_normalized:+.4f} FUND={funding_bias:+.4f} | "
            f"VOL={self.realized_vol:.4f} ({regime}) | THR={threshold:.2f}"
        )

        if signal_score > threshold:
            self._price_and_log("YES", signal_score)
        elif signal_score < -threshold:
            self._price_and_log("NO", signal_score)

    def _price_and_log(self, direction: str, signal_score: float) -> None:
        """Compute fair value, check edge, and optionally place order."""
        if self.latest_spot <= 0 or self.realized_vol <= 0:
            self.log.warning(
                f"SIGNAL: PREDICT {direction} | score={signal_score:.4f} "
                f"(pricing skipped — no spot/vol data yet)"
            )
            return

        # Use current spot as both S and K (ATM approximation for 5-min market)
        # In production, K comes from the specific Polymarket market contract
        K = self.latest_spot
        fv_yes_val = fair_value_yes(
            S=self.latest_spot,
            K=K,
            sigma=self.realized_vol,
            T=self.T,
        )
        fv_yes = Decimal(str(fv_yes_val))

        # Fetch Polymarket midpoint as the market's implied probability
        market_prob_val: float | None = None
        if self.executor and self.polymarket_token_id:
            market_prob_val = self.executor.get_midpoint(self.polymarket_token_id)

        if market_prob_val is not None:
            market_prob = Decimal(str(market_prob_val))
            # Compute edge: how much our model disagrees with the market
            if direction == "YES":
                model_edge = Decimal(str(edge(float(fv_yes), float(market_prob))))
            else:
                model_edge = Decimal(
                    str(edge(float(1 - fv_yes), float(1 - market_prob)))
                )

            self.log.warning(
                f"SIGNAL: PREDICT {direction} | score={signal_score:.4f} | "
                f"spot={self.latest_spot:.2f} vol={self.realized_vol:.4f} | "
                f"fair_yes={fv_yes:.4f} market={market_prob:.4f} edge={model_edge:.4f}"
            )

            # Only trade if edge exceeds 5% threshold
            if abs(model_edge) >= MIN_EDGE:
                self._place_order(direction, model_edge, market_prob, fv_yes)
            else:
                self.log.info(
                    f"Edge {model_edge:.4f} below {MIN_EDGE} threshold — no trade"
                )
        else:
            self.log.warning(
                f"SIGNAL: PREDICT {direction} | score={signal_score:.4f} | "
                f"spot={self.latest_spot:.2f} vol={self.realized_vol:.4f} "
                f"fair_yes={fv_yes:.4f} fair_no={1 - fv_yes:.4f} "
                f"(no market data — execution skipped)"
            )

    def _place_order(
        self,
        direction: str,
        model_edge: Decimal,
        market_prob: Decimal,
        fv_yes: Decimal,
    ) -> None:
        """Place a limit order on Polymarket when edge is sufficient."""
        if not self.executor or not self.polymarket_token_id:
            return

        # Risk gate: check drawdown + heartbeat before any order
        if self.risk_manager:
            now_ns = self.clock.timestamp_ns()
            if not self.risk_manager.can_trade(now_ns):
                self.log.warning("ORDER BLOCKED: risk manager halted trading")
                self.executor.cancel_all_orders()
                return

        # Position sizing via Kelly Criterion
        if direction == "YES":
            win_prob = fv_yes
        else:
            win_prob = Decimal("1.0") - fv_yes

        if self.risk_manager:
            # win_payout and loss_amount are both the price (binary option: risk price to win price)
            order_price = (
                fv_yes if direction == "YES" else Decimal("1.0") - fv_yes
            ).quantize(Decimal("0.01"))
            size = self.risk_manager.kelly_size(
                win_prob=win_prob,
                win_payout=Decimal("1.0") - order_price,  # profit if win
                loss_amount=order_price,  # amount risked
            )
            if size <= Decimal("0"):
                self.log.info("Kelly size is zero — no trade")
                return
        else:
            size = DEFAULT_ORDER_SIZE
            order_price = (
                fv_yes if direction == "YES" else Decimal("1.0") - fv_yes
            ).quantize(Decimal("0.01"))

        # BUY Yes token if we predict YES, BUY No (= SELL Yes) if we predict NO
        if direction == "YES":
            side = "BUY"
            price = fv_yes.quantize(Decimal("0.01"))
        else:
            side = "SELL"
            price = fv_yes.quantize(Decimal("0.01"))

        result = self.executor.place_limit_order(
            token_id=self.polymarket_token_id,
            side=side,
            price=float(price),
            size=float(size),
        )

        if result.success:
            self.log.warning(
                f"ORDER PLACED: {side} {size:.4f}@{price:.2f} | "
                f"edge={model_edge:.4f} order_id={result.order_id}"
            )
        else:
            self.log.error(f"ORDER FAILED: {result.error}")
