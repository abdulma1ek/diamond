"""Smoke tests for Polymarket CLOB V2 execution layer.

Verifies: import chain, OrderArgsV2 field contract, PolymarketExecutor
construction, and TradeResult shape. No network calls; no private key needed.
"""

from decimal import Decimal

from py_clob_client_v2 import OrderArgsV2, PartialCreateOrderOptions, OrderType
from py_clob_client_v2.constants import POLYGON

from src.execution import (
    BalanceAllowance,
    CLOB_HOST,
    FeeParameters,
    LivePreflightResult,
    OrderBookDiagnostic,
    OrderBookSnapshot,
    PUSD_CONTRACT,
    PolymarketExecutor,
    TradeResult,
)


def test_polygon_chain_id():
    assert POLYGON == 137


def test_pusd_contract_address_format():
    assert PUSD_CONTRACT.startswith("0x")
    assert len(PUSD_CONTRACT) == 42


def test_order_args_v2_fields():
    """V2 order struct has the fields execution.py relies on."""
    import dataclasses
    fields = {f.name for f in dataclasses.fields(OrderArgsV2)}
    assert {"token_id", "price", "size", "side", "expiration", "builder_code", "metadata"} <= fields


def test_partial_create_order_options_fields():
    import dataclasses
    fields = {f.name for f in dataclasses.fields(PartialCreateOrderOptions)}
    assert {"tick_size", "neg_risk"} <= fields


def test_order_type_gtc_exists():
    members = getattr(OrderType, "__members__", {})
    assert hasattr(OrderType, "GTC") or "GTC" in str(members or OrderType)


def test_executor_instantiates_without_credentials():
    """L0 read-only executor must construct without private key or creds."""
    ex = PolymarketExecutor()
    assert ex.client is not None


def test_executor_clob_host_default():
    assert CLOB_HOST == "https://clob.polymarket.com"


def test_trade_result_success_shape():
    r = TradeResult(success=True, order_id="abc123")
    assert r.success is True
    assert r.order_id == "abc123"
    assert r.error is None


def test_trade_result_failure_shape():
    r = TradeResult(success=False, error="timeout")
    assert r.success is False
    assert r.order_id is None
    assert r.error == "timeout"


def test_order_book_snapshot_decimal_fields():
    snap = OrderBookSnapshot(
        best_bid=Decimal("0.45"),
        best_ask=Decimal("0.47"),
        midpoint=Decimal("0.46"),
        bid_depth=Decimal("500"),
        ask_depth=Decimal("300"),
    )
    assert snap.midpoint == Decimal("0.46")
    assert isinstance(snap.bid_depth, Decimal)


def test_order_book_diagnostic_shape():
    diagnostic = OrderBookDiagnostic(
        status="empty_book",
        token_id="0xYES",
        bid_levels=0,
        ask_levels=0,
    )

    assert diagnostic.ok is False
    assert diagnostic.snapshot is None


def test_order_book_diagnostic_ok_with_thin_bid():
    ex = PolymarketExecutor()
    ex.client.get_order_book = lambda token_id: {
        "bids": [],
        "asks": [{"price": "0.42", "size": "10"}],
    }

    diagnostic = ex.get_order_book_diagnostic("0xYES", force_refresh=True)

    assert diagnostic.status == "ok_thin_bid"
    assert diagnostic.ok is True
    assert diagnostic.snapshot is not None
    assert diagnostic.snapshot.best_ask == Decimal("0.42")
    assert diagnostic.bid_levels == 0
    assert diagnostic.ask_levels == 1


def test_order_book_diagnostic_classifies_empty_book():
    ex = PolymarketExecutor()
    ex.client.get_order_book = lambda token_id: {"bids": [], "asks": []}

    diagnostic = ex.get_order_book_diagnostic("0xYES", force_refresh=True)

    assert diagnostic.status == "empty_book"
    assert diagnostic.ok is False


def test_order_book_diagnostic_classifies_api_rate_limit():
    ex = PolymarketExecutor()

    def raise_rate_limit(token_id):
        raise RuntimeError("429 rate limit exceeded")

    ex.client.get_order_book = raise_rate_limit

    diagnostic = ex.get_order_book_diagnostic("0xYES", force_refresh=True)

    assert diagnostic.status == "api_rate_limited"
    assert diagnostic.ok is False
    assert "429" in (diagnostic.error or "")


def test_order_args_v2_gtc_defaults():
    """Verify execution.py's GTC defaults build a valid V2 order struct."""
    args = OrderArgsV2(
        token_id="0xdeadbeef",
        price=0.45,
        size=10.0,
        side="BUY",
        expiration=0,
        builder_code="",
        metadata="",
    )
    assert args.token_id == "0xdeadbeef"
    assert args.expiration == 0
    assert args.side == "BUY"


def test_fee_parameters_shape():
    params = FeeParameters(
        fee_rate=Decimal("0.07"),
        fee_exponent=Decimal("1"),
        fee_rate_bps=700,
        source="market_info",
    )
    assert params.fee_rate == Decimal("0.07")
    assert params.fee_exponent == Decimal("1")
    assert params.fee_rate_bps == 700


def test_fee_parameters_prefer_market_info():
    ex = PolymarketExecutor()
    ex.client.get_clob_market_info = lambda condition_id: {
        "fd": {"r": 0.07, "e": 1},
        "tbf": 700,
    }

    params = ex.get_fee_parameters("0xYES", condition_id="0xCOND")

    assert params is not None
    assert params.fee_rate == Decimal("0.07")
    assert params.fee_exponent == Decimal("1")
    assert params.fee_rate_bps == 700
    assert params.source == "market_info"


def test_fee_parameters_fallback_to_bps():
    ex = PolymarketExecutor()
    ex.client.get_fee_rate_bps = lambda token_id: 700
    ex.client.get_fee_exponent = lambda token_id: 1

    params = ex.get_fee_parameters("0xYES")

    assert params is not None
    assert params.fee_rate == Decimal("0.07")
    assert params.fee_exponent == Decimal("1")
    assert params.source == "fee_rate_bps"


def test_calculate_fee_per_share_uses_dynamic_params():
    ex = PolymarketExecutor()
    ex.client.get_fee_rate_bps = lambda token_id: 700
    ex.client.get_fee_exponent = lambda token_id: 1

    fee = ex.calculate_fee_per_share("0xYES", Decimal("0.50"))

    assert fee == Decimal("0.0175")


def test_live_preflight_without_credentials_fails_before_network():
    ex = PolymarketExecutor()

    result = ex.preflight_live_trading()

    assert isinstance(result, LivePreflightResult)
    assert result.ready is False
    assert any("PRIVATE_KEY" in err for err in result.errors)
    assert any("API_KEY" in err for err in result.errors)


def test_live_preflight_checks_collateral_balance_and_allowance():
    ex = PolymarketExecutor(rpc_url="https://polygon.example")
    ex._has_private_key = True
    ex._has_api_creds = True
    ex.get_collateral_balance_allowance = lambda: BalanceAllowance(
        balance=Decimal("0.5"),
        allowance=Decimal("10"),
        raw={"balance": "0.5", "allowance": "10"},
    )

    result = ex.preflight_live_trading(min_pusd_balance=Decimal("1"))

    assert result.ready is False
    assert any("pUSD balance" in err for err in result.errors)
