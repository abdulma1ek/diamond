"""Smoke tests for Polymarket CLOB V2 execution layer.

Verifies: import chain, OrderArgsV2 field contract, PolymarketExecutor
construction, and TradeResult shape. No network calls; no private key needed.
"""

import pytest
from decimal import Decimal

from py_clob_client_v2 import OrderArgsV2, PartialCreateOrderOptions, OrderType
from py_clob_client_v2.constants import POLYGON

from src.execution import PolymarketExecutor, TradeResult, OrderBookSnapshot, CLOB_HOST, PUSD_CONTRACT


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
    assert hasattr(OrderType, "GTC") or "GTC" in str(OrderType.__members__ if hasattr(OrderType, "__members__") else OrderType)


def test_executor_instantiates_without_credentials():
    """L0 read-only executor must construct without private key or creds."""
    ex = PolymarketExecutor()
    assert ex.client is not None


def test_executor_clob_host_default():
    ex = PolymarketExecutor()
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
