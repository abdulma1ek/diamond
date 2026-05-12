from decimal import Decimal
from unittest.mock import patch

from src.shadow_trader import ShadowLedger


def test_shadow_ledger_records_one_prediction_per_window():
    ledger = ShadowLedger(stake=Decimal("0.10"))

    with patch("src.shadow_trader.time.time", return_value=1_000.0):
        first = ledger.record_prediction(
            direction="YES",
            window_start=1_000,
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.50"),
            market_no=Decimal("0.50"),
            signal_score=0.4,
            fair_value=Decimal("0.80"),
            edge=Decimal("0.23"),
            fee=Decimal("0.01"),
            settle_ts=1_060.0,
            settlement_price=Decimal("100010"),
        )
        duplicate = ledger.record_prediction(
            direction="YES",
            window_start=1_000,
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.50"),
            market_no=Decimal("0.50"),
            signal_score=0.4,
            fair_value=Decimal("0.80"),
            edge=Decimal("0.23"),
            fee=Decimal("0.01"),
            settle_ts=1_060.0,
            settlement_price=Decimal("100010"),
        )

    assert first is not None
    assert duplicate is None
    assert ledger.pending == [first]


def test_shadow_ledger_settles_without_balance_side_effects():
    ledger = ShadowLedger(stake=Decimal("0.10"))

    with patch("src.shadow_trader.time.time", return_value=1_000.0):
        pred = ledger.record_prediction(
            direction="YES",
            window_start=1_000,
            btc_spot=Decimal("100000"),
            market_yes=Decimal("0.50"),
            market_no=Decimal("0.50"),
            signal_score=0.4,
            fair_value=Decimal("0.80"),
            edge=Decimal("0.23"),
            fee=Decimal("0.01"),
            settle_ts=1_060.0,
            settlement_price=Decimal("100010"),
        )

    assert pred is not None
    assert ledger.due_predictions(now=1_059.0) == []
    assert ledger.due_predictions(now=1_061.0) == [pred]

    settled = ledger.settle_prediction(pred, Decimal("100020"))

    assert settled is pred
    assert pred.correct is True
    assert pred.pnl == Decimal("0.10")
    assert ledger.total_pnl == Decimal("0.10")
    assert ledger.wins == 1
    assert ledger.losses == 0
    assert ledger.pending == []
