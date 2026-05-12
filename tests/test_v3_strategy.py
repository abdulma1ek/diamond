from decimal import Decimal
from unittest.mock import MagicMock, PropertyMock, patch

from nautilus_trader.model.objects import Price
from nautilus_trader.trading.config import StrategyConfig

from src.execution import OrderBookDiagnostic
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
