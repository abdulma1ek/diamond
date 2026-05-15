from decimal import Decimal
from unittest.mock import MagicMock, PropertyMock, patch

from nautilus_trader.model.objects import Price
from nautilus_trader.trading.config import StrategyConfig

from src.execution import OrderBookDiagnostic, OrderBookSnapshot
from src.paper_trader import Prediction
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


def test_v3_settles_with_safe_stale_close_tick_when_outcome_decisive():
    log_engine = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-SETTLE-FALLBACK-TEST"),
        log_engine=log_engine,
    )
    pred = Prediction(
        direction="NO",
        btc_entry=Decimal("78901.60"),
        market_yes=Decimal("0.29"),
        market_no=Decimal("0.72"),
        entry_price=Decimal("0.72"),
        num_tokens=Decimal("0.1388888889"),
        stake=Decimal("0.10"),
        signal_score=-0.31,
        fair_value=Decimal("0.0001"),
        model_edge=Decimal("0.2258"),
        timestamp=900.0,
        settle_ts=1_000.0,
        settlement_price=Decimal("79039.40"),
    )
    strategy.latest_spot = Price.from_str("78722.20")
    strategy.paper.predictions.append(pred)
    strategy.paper.pending.append(pred)
    strategy._settlement_spots.append((_ns(1_007.444), Price.from_str("78722.20")))

    with (
        patch("src.paper_trader.time.time", return_value=1_030.0),
        patch.object(strategy, "_refresh_market_window"),
    ):
        strategy._on_settle_timer(event=None, print_scoreboard=False)

    assert pred.settled is True
    assert pred.correct is True
    assert strategy.paper.pending == []
    log_engine.technical.assert_any_call(
        "settlement_fallback",
        {
            "reason": "safe_stale_close_tick",
            "prediction_index": 1,
            "direction": "NO",
            "close_age_s": 7.444,
            "max_close_age_s": 2.0,
            "fallback_max_close_age_s": 10.0,
            "settlement_price": 79039.4,
            "settlement_btc": 78722.2,
            "distance_from_strike": 317.2,
            "min_distance_from_strike": 79.0394,
        },
    )
    trade_event = log_engine.trade.call_args.args[0]
    assert trade_event["settlement_source"] == "safe_stale_close_tick"
    assert trade_event["close_age_s"] == 7.444


def test_v3_keeps_ambiguous_stale_close_tick_pending():
    log_engine = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-SETTLE-AMBIGUOUS-TEST"),
        log_engine=log_engine,
    )
    pred = Prediction(
        direction="NO",
        btc_entry=Decimal("78901.60"),
        market_yes=Decimal("0.29"),
        market_no=Decimal("0.72"),
        entry_price=Decimal("0.72"),
        num_tokens=Decimal("0.1388888889"),
        stake=Decimal("0.10"),
        signal_score=-0.31,
        fair_value=Decimal("0.0001"),
        model_edge=Decimal("0.2258"),
        timestamp=900.0,
        settle_ts=1_000.0,
        settlement_price=Decimal("79039.40"),
    )
    strategy.latest_spot = Price.from_str("79020.00")
    strategy.paper.predictions.append(pred)
    strategy.paper.pending.append(pred)
    strategy._settlement_spots.append((_ns(1_007.444), Price.from_str("79020.00")))

    with (
        patch("src.paper_trader.time.time", return_value=1_030.0),
        patch.object(strategy, "_refresh_market_window"),
        patch.object(strategy, "_log_settlement_delay") as log_delay,
    ):
        strategy._on_settle_timer(event=None, print_scoreboard=False)

    assert pred.settled is False
    assert strategy.paper.pending == [pred]
    log_delay.assert_called_once_with(pred, 7.444)


def test_market_phase_label_classifies_lifecycle():
    assert _market_phase_label(295, window_age_s=5) == "opening"
    assert _market_phase_label(120, window_age_s=90) == "active"
    assert _market_phase_label(25, window_age_s=275) == "expiry"


def test_v3_up_down_strike_uses_open_spot_when_market_resolves_after_boundary():
    actor = MagicMock()
    log_engine = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-OPEN-STRIKE-TEST"),
        log_engine=log_engine,
        polymarket_actor=actor,
    )
    window = MarketWindow(
        slug="btc-updown-5m-1000",
        question="Bitcoin Up or Down",
        strike=0.0,
        yes_token_id="YES_TOKEN",
        no_token_id="NO_TOKEN",
        start_ts=1_000,
        end_ts=1_300,
        active=True,
        closed=False,
        condition_id="COND",
    )
    strategy._settlement_spots.append(
        (_ns(1_000.4), Price.from_str("80001.20"))
    )

    with (
        patch("src.paper_strategy.fetch_current_market", return_value=window),
        patch.object(strategy, "_current_window_age_s", return_value=25.0),
    ):
        strategy._refresh_market_window()

    assert strategy.K == Price.from_str("80001.20")
    actor.set_assets.assert_called_with(["YES_TOKEN", "NO_TOKEN"])
    assert log_engine.technical.call_args_list[-1].args[0] == "strike_initialized"
    assert log_engine.technical.call_args_list[-1].args[1]["source"] == "open_spot"


def test_v3_up_down_strike_requires_open_spot_but_still_syncs_assets():
    actor = MagicMock()
    log_engine = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-OPEN-STRIKE-SKIP-TEST"),
        log_engine=log_engine,
        polymarket_actor=actor,
    )
    window = MarketWindow(
        slug="btc-updown-5m-1000",
        question="Bitcoin Up or Down",
        strike=0.0,
        yes_token_id="YES_TOKEN",
        no_token_id="NO_TOKEN",
        start_ts=1_000,
        end_ts=1_300,
        active=True,
        closed=False,
        condition_id="COND",
    )
    strategy._settlement_spots.append(
        (_ns(1_025.0), Price.from_str("80025.00"))
    )

    with (
        patch("src.paper_strategy.fetch_current_market", return_value=window),
        patch.object(strategy, "_current_window_age_s", return_value=25.0),
    ):
        strategy._refresh_market_window()

    assert strategy.K is None
    actor.set_assets.assert_called_with(["YES_TOKEN", "NO_TOKEN"])
    assert log_engine.technical.call_args_list[-1].args[0] == "strike_init_skipped"
    assert (
        log_engine.technical.call_args_list[-1].args[1]["reason"]
        == "open_spot_unavailable"
    )


def test_v3_on_stop_uses_ledger_aware_settlement_path():
    log_engine = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-STOP-TEST"),
        log_engine=log_engine,
    )

    with (
        patch.object(strategy, "_on_settle_timer") as mock_settle,
        patch.object(V3ProductionStrategy, "log", new_callable=PropertyMock),
        patch.object(SignalGenerationStrategy, "on_stop") as mock_base_stop,
    ):
        strategy.on_stop()

    mock_settle.assert_called_once_with(event=None, print_scoreboard=False)
    mock_base_stop.assert_called_once_with(strategy)
    assert strategy._state.engine_status == "STOPPED"
    log_engine.update_state.assert_called_with(strategy._state, force=True)
    log_engine.technical.assert_any_call("strategy_stop", {"status": "stopped"})


def test_v3_skips_trade_when_market_settles_after_finite_run_deadline():
    log_engine = MagicMock()
    strategy = V3ProductionStrategy(
        config=StrategyConfig(strategy_id="V3-FINITE-DEADLINE-TEST"),
        log_engine=log_engine,
    )
    strategy._current_window = MarketWindow(
        slug="btc-updown-5m-1000",
        question="Bitcoin Up or Down",
        strike=80000.0,
        yes_token_id="YES_TOKEN",
        no_token_id="NO_TOKEN",
        start_ts=1_000,
        end_ts=1_300,
        active=True,
        closed=False,
        condition_id="COND",
    )
    strategy.K = Price.from_str("80000.00")
    strategy.finite_run_deadline_ts = 1_200.0

    strategy._price_and_log("NO", Decimal("-0.25"))

    assert strategy.trades_skipped == 1
    log_engine.thinking.assert_called_once()
    decision = log_engine.thinking.call_args.args[1]
    assert decision["action"] == "SKIP"
    assert "settles after finite paper run deadline" in decision["reason"]
    assert strategy.paper.predictions == []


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
