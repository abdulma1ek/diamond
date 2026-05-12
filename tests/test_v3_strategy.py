from decimal import Decimal
from unittest.mock import MagicMock, PropertyMock, patch

from nautilus_trader.model.objects import Price
from nautilus_trader.trading.config import StrategyConfig

from src.execution import OrderBookDiagnostic, OrderBookSnapshot
from src.polymarket_feed import MarketWindow
from src.strategy import SignalGenerationStrategy
from src.v3_strategy import (
    V3ProductionStrategy,
    _market_phase_label,
    _nearest_settlement_spot,
)


def _ns(seconds: float) -> int:
    return int(seconds * 1_000_000_000)


def test_nearest_settlement_spot_accepts_close_tick():
    price, age_s = _nearest_settlement_spot(
        [(_ns(1_000.50), Price.from_str("100050.00"))],
        target_ts_s=1_000.0,
        max_age_s=1.0,
    )

    assert price == Decimal("100050.00")
    assert age_s == 0.5


def test_nearest_settlement_spot_rejects_stale_tick():
    price, age_s = _nearest_settlement_spot(
        [(_ns(1_003.00), Price.from_str("100050.00"))],
        target_ts_s=1_000.0,
        max_age_s=1.0,
    )

    assert price is None
    assert age_s == 3.0


def test_market_phase_label_classifies_lifecycle():
    assert _market_phase_label(295, window_age_s=5) == "opening"
    assert _market_phase_label(120, window_age_s=90) == "active"
    assert _market_phase_label(25, window_age_s=275) == "expiry"


def test_v3_on_stop_uses_ledger_aware_settlement_path():
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-STOP-TEST"),
        log_engine=MagicMock(),
    )

    with (
        patch.object(strategy, "_on_settle_timer") as mock_settle,
        patch.object(V3ProductionStrategy, "log", new_callable=PropertyMock),
        patch.object(SignalGenerationStrategy, "on_stop") as mock_base_stop,
    ):
        strategy.on_stop()

    mock_settle.assert_called_once_with(event=None, print_scoreboard=False)
    mock_base_stop.assert_called_once_with(strategy)


def test_v3_rest_price_issue_prioritizes_actionable_api_status():
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-DIAG-TEST"),
        log_engine=MagicMock(),
    )

    assert (
        strategy._rest_price_issue("api_rate_limited", "empty_book")
        == "rest_api_rate_limited"
    )
    assert (
        strategy._rest_price_issue("ok", "missing_ask")
        == "rest_missing_ask"
    )
    assert (
        strategy._rest_price_issue("ok", "ok_thin_bid")
        == "rest_invalid_combined_price"
    )


def test_v3_book_diag_detail_is_json_safe():
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-DIAG-DETAIL-TEST"),
        log_engine=MagicMock(),
    )
    diagnostic = OrderBookDiagnostic(
        status="api_timeout",
        token_id="0xYES",
        error="timed out",
    )

    detail = strategy._book_diag_detail(diagnostic)

    assert detail["status"] == "api_timeout"
    assert detail["bid_depth"] == 0.0
    assert detail["ask_depth"] == 0.0
    assert detail["error"] == "timed out"


def test_v3_executable_price_allows_missing_opposite_yes_ask_for_no_trade():
    executor = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-SIDE-PRICE-TEST"),
        log_engine=MagicMock(),
        polymarket_executor=executor,
    )
    strategy._current_window = MarketWindow(
        slug="btc-updown-5m-1",
        question="Bitcoin Up or Down",
        strike=80000.0,
        yes_token_id="YES_TOKEN",
        no_token_id="NO_TOKEN",
        start_ts=1,
        end_ts=301,
        active=True,
        closed=False,
        condition_id="COND",
    )
    yes_diag = OrderBookDiagnostic(
        status="missing_ask",
        token_id="YES_TOKEN",
        bid_levels=99,
        ask_levels=0,
    )
    no_diag = OrderBookDiagnostic(
        status="ok_thin_bid",
        token_id="NO_TOKEN",
        snapshot=OrderBookSnapshot(
            best_bid=Decimal("0"),
            best_ask=Decimal("0.01"),
            midpoint=Decimal("0.005"),
            bid_depth=Decimal("0"),
            ask_depth=Decimal("100"),
        ),
        bid_levels=0,
        ask_levels=10,
    )
    executor.get_order_book_diagnostic.side_effect = [yes_diag, no_diag]

    target, market_yes, market_no = strategy._get_executable_poly_prices_decimal(
        direction="NO",
        force_refresh=True,
    )

    assert target == Decimal("0.01")
    assert market_no == Decimal("0.01")
    assert market_yes == Decimal("0.99")
    assert strategy._get_price_source() == "REST_FORCED_PARTIAL"
    assert strategy._last_poly_price_detail["inferred_opposite_side"] == "YES"


def test_v3_executable_price_blocks_missing_target_side_ask():
    executor = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-SIDE-PRICE-BLOCK-TEST"),
        log_engine=MagicMock(),
        polymarket_executor=executor,
    )
    strategy._current_window = MarketWindow(
        slug="btc-updown-5m-1",
        question="Bitcoin Up or Down",
        strike=80000.0,
        yes_token_id="YES_TOKEN",
        no_token_id="NO_TOKEN",
        start_ts=1,
        end_ts=301,
        active=True,
        closed=False,
        condition_id="COND",
    )
    yes_diag = OrderBookDiagnostic(
        status="missing_ask",
        token_id="YES_TOKEN",
        bid_levels=99,
        ask_levels=0,
    )
    no_diag = OrderBookDiagnostic(
        status="ok",
        token_id="NO_TOKEN",
        snapshot=OrderBookSnapshot(
            best_bid=Decimal("0.02"),
            best_ask=Decimal("0.03"),
            midpoint=Decimal("0.025"),
            bid_depth=Decimal("10"),
            ask_depth=Decimal("100"),
        ),
        bid_levels=5,
        ask_levels=10,
    )
    executor.get_order_book_diagnostic.side_effect = [yes_diag, no_diag]

    target, market_yes, market_no = strategy._get_executable_poly_prices_decimal(
        direction="YES",
        force_refresh=True,
    )

    assert target is None
    assert market_yes is None
    assert market_no == Decimal("0.03")
    assert strategy._last_poly_price_issue == "rest_yes_missing_ask"
