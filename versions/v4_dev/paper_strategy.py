"""Paper trading strategy synced to live Polymarket 5-min BTC markets.

Dynamically resolves the current 5-min market's token IDs, fetches
real YES/NO prices, simulates buying tokens, and evaluates after
the window settles. No real orders placed.
"""

from datetime import timedelta
from decimal import Decimal

from nautilus_trader.common.enums import LogColor

from src.execution import PolymarketExecutor
from src.paper_trader import PaperTrader
from src.polymarket_feed import fetch_current_market, MarketWindow
from src.pricing import fair_value_yes, edge
from src.strategy import SignalGenerationStrategy, MIN_EDGE

# How often (seconds) to check for settled predictions
SETTLE_INTERVAL_S: int = 30

# Print scoreboard every N settle checks
SCOREBOARD_INTERVAL: int = 10  # every 5 minutes (30s * 10)


class PaperTradingStrategy(SignalGenerationStrategy):
    """Live paper trading synced to Polymarket 5-min BTC markets.

    Each 5-minute window, dynamically fetches the current market's
    token IDs and YES/NO prices from Polymarket. Simulates buying
    tokens and settles after the window closes.
    """

    def __init__(
        self,
        config,
        starting_balance: Decimal = Decimal("10.0"),
        polymarket_executor: PolymarketExecutor | None = None,
        **kwargs,
    ) -> None:
        super().__init__(
            config=config,
            executor=polymarket_executor,
            polymarket_token_id=None,  # resolved dynamically
            **kwargs,
        )
        self.paper = PaperTrader(starting_balance=starting_balance)
        self._settle_count: int = 0
        self._current_window: MarketWindow | None = None
        self._last_window_ts: int = 0

    def on_start(self) -> None:
        super().on_start()

        # Timer to settle predictions and refresh market window
        self.clock.set_timer(
            name="settle_predictions",
            interval=timedelta(seconds=SETTLE_INTERVAL_S),
            callback=self._on_settle_timer,
        )

        # Fetch initial market window
        self._refresh_market_window()

        market_status = "CONNECTED" if self.executor else "OFFLINE (using model prices)"
        self.log.warning(
            f"Paper trading active | balance=${self.paper.balance:.2f} | "
            f"Polymarket: {market_status}",
            color=LogColor.BLUE,
        )

    def _refresh_market_window(self) -> None:
        """Fetch the current 5-min market from Polymarket."""
        window = fetch_current_market()
        if window and window.start_ts != self._last_window_ts:
            self._current_window = window
            self._last_window_ts = window.start_ts
            self.log.warning(
                f"MARKET WINDOW: {window.question} | "
                f"YES={window.yes_token_id[:20]}... | "
                f"active={window.active}",
                color=LogColor.BLUE,
            )

    def _on_settle_timer(self, event) -> None:
        """Called every 30s to settle predictions and refresh market."""
        if self.latest_spot <= 0:
            return

        # Settle old predictions
        settled = self.paper.settle_predictions(Decimal(str(self.latest_spot)))

        # Update RiskManager with new balance
        if self.risk_manager:
            self.risk_manager.update_balance(self.paper.balance)

        # Refresh market window (token IDs rotate every 5 min)
        self._refresh_market_window()

        self._settle_count += 1
        if self._settle_count % SCOREBOARD_INTERVAL == 0 or settled:
            self.log.warning(self.paper.get_scoreboard(), color=LogColor.GREEN)

    # Override: fetch real Polymarket prices and paper trade
    def _price_and_log(self, direction: str, signal_score: float) -> None:
        """Override: use live Polymarket prices for paper trading."""
        if self.latest_spot <= 0 or self.realized_vol <= 0:
            return

        # Ensure we have a valid market window before pricing
        if not self._current_window or self._current_window.closed:
            self._refresh_market_window()
            if not self._current_window:
                self.log.error("SIGNAL BLOCKED | No active market window resolved")
                return

        # Compute our model's fair value
        K = self.latest_spot
        fv_yes_val = fair_value_yes(
            S=self.latest_spot,
            K=K,
            sigma=self.realized_vol,
            T=self.T,
        )
        fv_yes = Decimal(str(fv_yes_val))

        # Fetch real Polymarket prices
        market_yes: Decimal | None = None
        market_no: Decimal | None = None
        spread: Decimal = Decimal("0")
        liquidity: Decimal = Decimal("0")
        window = self._current_window

        if self.executor and window:
            # Force refresh to get absolutely fresh prices on signal
            yes_book = self.executor.get_order_book(
                window.yes_token_id, force_refresh=True
            )
            no_book = self.executor.get_order_book(
                window.no_token_id, force_refresh=True
            )

            if yes_book and no_book:
                market_yes = yes_book.best_ask
                market_no = no_book.best_ask
                spread = (market_yes + market_no) - Decimal("1.0")
                liquidity = min(yes_book.ask_depth, no_book.ask_depth)

                # Check for stale data (e.g. price haven't moved or are suspect)
                if market_yes == Decimal("0.99") and market_no == Decimal("0.99"):
                    self.log.info(
                        "MARKET WARNING | Prices suspect (0.99/0.99) - checking midpoint fallback"
                    )
                    mid_yes = self.executor.get_midpoint(window.yes_token_id)
                    if mid_yes:
                        market_yes = mid_yes.quantize(Decimal("0.01"))
                        market_no = (Decimal("1.0") - market_yes).quantize(
                            Decimal("0.01")
                        )
                        source = "POLYMARKET_MID"
                    else:
                        source = "POLYMARKET_STALE"
                else:
                    source = "POLYMARKET_LIVE"
            elif yes_book:
                market_yes = yes_book.best_ask
                market_no = (Decimal("1.0") - yes_book.best_bid).quantize(
                    Decimal("0.01")
                )
                source = "POLYMARKET_IMPLIED"
            else:
                source = "MODEL_FALLBACK"
        else:
            source = "NO_EXECUTOR"

        # Fallback: use model fair value as synthetic price if no market data
        if market_yes is None or market_no is None:
            market_yes = fv_yes.quantize(Decimal("0.01"))
            market_no = (Decimal("1.0") - market_yes).quantize(Decimal("0.01"))
            source = "MODEL_SYNTHETIC"

        # Compute edge
        if direction == "YES":
            model_edge_val = Decimal(str(edge(float(fv_yes), float(market_yes))))
            target_price = market_yes
        else:
            model_edge_val = Decimal(str(edge(1 - float(fv_yes), float(market_no))))
            target_price = market_no

        from time import time

        time_left = int(window.end_ts - time()) if window else 0
        window_label = window.question[-30:] if window else "NO_MARKET"

        # Observability Metrics
        self.log.warning(
            f"SIGNAL [{direction}] | edge={model_edge_val:+.4f} | price={target_price:.2f} | "
            f"FV={fv_yes:.4f} | score={signal_score:+.2f} | "
            f"src={source} | time={time_left}s | {window_label}",
            color=LogColor.YELLOW,
        )

        # Only trade if edge exceeds minimum
        if abs(model_edge_val) < MIN_EDGE:
            self.log.info(
                f"EDGE INSUFFICIENT ({model_edge_val:.4f} < {MIN_EDGE}) — skipping trade"
            )
            return

        # Determine stake fraction via Kelly
        stake_fraction = Decimal("0.10")
        if self.risk_manager and self.risk_manager.current_balance > 0:
            win_prob = fv_yes if direction == "YES" else (Decimal("1.0") - fv_yes)
            token_price = market_yes if direction == "YES" else market_no

            if Decimal("0.01") < token_price < Decimal("0.99"):
                kelly = self.risk_manager.kelly_size(
                    win_prob=win_prob,
                    win_payout=Decimal("1.0") - token_price,
                    loss_amount=token_price,
                )
                if kelly > 0:
                    stake_fraction = min(
                        kelly / self.risk_manager.current_balance, Decimal("0.25")
                    )

        # Make the paper trade
        pred = self.paper.make_prediction(
            direction=direction,
            btc_spot=Decimal(str(self.latest_spot)),
            market_yes=market_yes,
            market_no=market_no,
            signal_score=signal_score,
            fair_value=fv_yes,
            stake_fraction=stake_fraction,
        )

        if pred:
            self.log.warning(
                f"EXECUTION | PAPER BUY {direction} | price={pred.entry_price:.2f} | "
                f"qty={pred.num_tokens:.2f} | stake=${pred.stake:.2f} | "
                f"bal=${self.paper.balance:.2f}",
                color=LogColor.GREEN,
            )

    # Block real order placement
    def _place_order(self, *args, **kwargs) -> None:
        """Disabled — paper trading only."""
        pass

    def on_stop(self) -> None:
        if self.latest_spot > 0:
            self.paper.settle_predictions(Decimal(str(self.latest_spot)))
        self.log.warning(self.paper.get_scoreboard(), color=LogColor.GREEN)
        super().on_stop()
