from decimal import Decimal

from nautilus_trader.model.objects import Price

from src.v3_strategy import _market_phase_label, _nearest_settlement_spot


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
