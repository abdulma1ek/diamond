from decimal import Decimal
from unittest.mock import patch

from src.paper_trader import PaperTrader


def test_prediction_debits_stake_at_entry():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        pred = trader.make_prediction(
            direction="YES",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.50"),
            market_no=Decimal("0.50"),
            signal_score=0.5,
            fair_value=Decimal("0.60"),
            stake_fraction=Decimal("0.10"),
        )

    assert pred is not None
    assert pred.stake == Decimal("10.00")
    assert pred.num_tokens == Decimal("20.0")
    assert trader.balance == Decimal("90.00")
    assert trader.open_stake == Decimal("10.00")
    assert trader.equity == Decimal("100.00")


def test_scoreboard_reports_equity_separately_from_cash():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        trader.make_prediction(
            direction="YES",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.50"),
            market_no=Decimal("0.50"),
            signal_score=0.5,
            fair_value=Decimal("0.60"),
            stake_fraction=Decimal("0.10"),
        )

    scoreboard = trader.get_scoreboard()

    assert "Equity:       $100.00" in scoreboard
    assert "Cash:         $90.00" in scoreboard
    assert "Open Stake:   $10.00" in scoreboard
    assert "ROI:          +0.0%" in scoreboard


def test_winning_prediction_adds_payout_only():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        trader.make_prediction(
            direction="YES",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.50"),
            market_no=Decimal("0.50"),
            signal_score=0.5,
            fair_value=Decimal("0.60"),
            stake_fraction=Decimal("0.10"),
        )

    with patch("src.paper_trader.time.time", return_value=1_301.0):
        settled = trader.settle_predictions(Decimal("100100"))

    assert len(settled) == 1
    assert settled[0].correct is True
    assert settled[0].pnl == Decimal("10.00")
    assert trader.balance == Decimal("110.00")
    assert trader.open_stake == Decimal("0")
    assert trader.equity == Decimal("110.00")
    assert trader.total_pnl == Decimal("10.00")


def test_prediction_can_settle_at_market_close_timestamp():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        trader.make_prediction(
            direction="NO",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.40"),
            market_no=Decimal("0.60"),
            signal_score=-0.5,
            fair_value=Decimal("0.40"),
            stake_fraction=Decimal("0.10"),
            settle_ts=1_060.0,
        )

    with patch("src.paper_trader.time.time", return_value=1_059.0):
        assert trader.settle_predictions(Decimal("99900")) == []

    with patch("src.paper_trader.time.time", return_value=1_061.0):
        settled = trader.settle_predictions(Decimal("99900"))

    assert len(settled) == 1
    assert settled[0].correct is True


def test_due_predictions_and_single_settlement():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        pred = trader.make_prediction(
            direction="NO",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.40"),
            market_no=Decimal("0.60"),
            signal_score=-0.5,
            fair_value=Decimal("0.40"),
            stake_fraction=Decimal("0.10"),
            settle_ts=1_060.0,
        )

    assert pred is not None
    assert trader.due_predictions(now=1_059.0) == []
    assert trader.due_predictions(now=1_061.0) == [pred]

    settled = trader.settle_prediction(pred, Decimal("99900"))

    assert settled is pred
    assert pred not in trader.pending
    assert trader.settle_prediction(pred, Decimal("99900")) is None


def test_prediction_settles_against_market_reference_price():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        trader.make_prediction(
            direction="NO",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.30"),
            market_no=Decimal("0.70"),
            signal_score=-0.5,
            fair_value=Decimal("0.20"),
            stake_fraction=Decimal("0.10"),
            settle_ts=1_060.0,
            settlement_price=Decimal("100100"),
        )

    with patch("src.paper_trader.time.time", return_value=1_061.0):
        settled = trader.settle_predictions(Decimal("100050"))

    assert len(settled) == 1
    assert settled[0].correct is True
    assert settled[0].settlement_price == Decimal("100100")


def test_losing_prediction_keeps_debited_stake_lost():
    trader = PaperTrader(starting_balance=Decimal("100.0"))

    with patch("src.paper_trader.time.time", return_value=1_000.0):
        trader.make_prediction(
            direction="YES",
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.25"),
            market_no=Decimal("0.75"),
            signal_score=0.5,
            fair_value=Decimal("0.60"),
            stake_fraction=Decimal("0.10"),
        )

    assert trader.balance == Decimal("90.00")

    with patch("src.paper_trader.time.time", return_value=1_301.0):
        settled = trader.settle_predictions(Decimal("99900"))

    assert len(settled) == 1
    assert settled[0].correct is False
    assert settled[0].pnl == Decimal("-10.00")
    assert trader.balance == Decimal("90.00")
    assert trader.open_stake == Decimal("0")
    assert trader.equity == Decimal("90.00")
    assert trader.total_pnl == Decimal("-10.00")
