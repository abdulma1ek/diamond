"""Polymarket CLOB V2 execution client for 5-minute BTC markets.

Wraps py-clob-client-v2 for order placement, cancellation, and market data.
All calls are synchronous HTTP — call from the Nautilus event loop via
run_in_executor to avoid blocking.

Authentication levels:
  L0: host only — read-only (order book, midpoint)
  L1: host + chain_id + key — can sign orders
  L2: L1 + api creds — can post/cancel orders

pUSD collateral: API operators must wrap USDC.e → pUSD via the Collateral
Onramp contract before placing first order. See wrap_usdc_to_pusd() below.
"""

import logging
import os
import time
import warnings
from dataclasses import dataclass
from decimal import Decimal

import urllib3

from py_clob_client_v2.client import ClobClient
from py_clob_client_v2.clob_types import (
    ApiCreds,
    OrderArgsV2,
    OrderType,
    PartialCreateOrderOptions,
)
from py_clob_client_v2.constants import POLYGON
from nautilus_trader.model.objects import Price, Quantity

log = logging.getLogger(__name__)

# Polymarket mainnet CLOB V2 endpoint
CLOB_HOST: str = "https://clob.polymarket.com"

# pUSD collateral token (Polygon mainnet, post V2 cutover 2026-04-28)
PUSD_CONTRACT: str = "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB"


def _ssl_verify() -> bool:
    verify = os.getenv("POLYMARKET_SSL_VERIFY", "1") != "0"
    if not verify:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return verify


def _proxy_url() -> str | None:
    return os.getenv("POLYMARKET_PROXY")


@dataclass(frozen=True)
class OrderBookSnapshot:
    """Simplified order book snapshot for strategy consumption."""

    best_bid: Decimal
    best_ask: Decimal
    midpoint: Decimal
    bid_depth: Decimal
    ask_depth: Decimal


@dataclass(frozen=True)
class TradeResult:
    """Result of an order submission."""

    success: bool
    order_id: str | None = None
    error: str | None = None


def wrap_usdc_to_pusd(amount_usdc: float, private_key: str, rpc_url: str) -> bool:
    """Wrap USDC.e into pUSD via the Polymarket Collateral Onramp contract.

    Must be called once before placing first order when switching to V2.
    Requires web3.py: `uv add web3`.

    TODO (Phase 1): implement once web3 is added to dependencies.
    Contract: PUSD_CONTRACT.wrap(uint256 amount) on Polygon mainnet.
    """
    log.error(
        "wrap_usdc_to_pusd() not yet implemented. Add web3 to deps and call "
        f"PUSD_CONTRACT.wrap({amount_usdc}) on Polygon via {rpc_url}. "
        "See docs/FUTURE.md Phase 1."
    )
    return False


class PolymarketExecutor:
    """Handles all Polymarket CLOB V2 interactions.

    Initialize with credentials for full trading access (L2),
    or without for read-only market data (L0).
    """

    def __init__(
        self,
        private_key: str | None = None,
        api_key: str | None = None,
        api_secret: str | None = None,
        api_passphrase: str | None = None,
        chain_id: int = POLYGON,
        host: str = CLOB_HOST,
        rpc_url: str | None = None,
    ) -> None:
        creds = None
        if api_key and api_secret and api_passphrase:
            creds = ApiCreds(
                api_key=api_key,
                api_secret=api_secret,
                api_passphrase=api_passphrase,
            )

        self.client = ClobClient(
            host=host,
            chain_id=chain_id,
            key=private_key,
            creds=creds,
        )

        proxy = _proxy_url()
        if proxy and hasattr(self.client, "session"):
            self.client.session.proxies = {"http": proxy, "https": proxy}
            self.client.session.verify = _ssl_verify()

        self.rpc_url = rpc_url
        self._tick_size_cache: dict[str, str] = {}
        self._book_cache: dict[str, tuple[float, OrderBookSnapshot]] = {}
        self._cache_expiry_s: float = 1.0

    # ── Market Data (L0) ──────────────────────────────────────────

    def get_order_book(
        self, token_id: str, force_refresh: bool = False
    ) -> OrderBookSnapshot | None:
        """Fetch order book and return simplified snapshot with short caching."""
        now = time.time()

        if not force_refresh and token_id in self._book_cache:
            ts, snapshot = self._book_cache[token_id]
            if now - ts < self._cache_expiry_s:
                return snapshot

        try:
            book = self.client.get_order_book(token_id)
            bids = book.bids or []
            asks = book.asks or []

            best_bid = Decimal(str(bids[0].price)) if bids else Decimal("0")
            best_ask = Decimal(str(asks[0].price)) if asks else Decimal("1")
            bid_depth = sum(Decimal(str(b.size)) for b in bids)
            ask_depth = sum(Decimal(str(a.size)) for a in asks)
            midpoint = (best_bid + best_ask) / Decimal("2")

            snapshot = OrderBookSnapshot(
                best_bid=best_bid,
                best_ask=best_ask,
                midpoint=midpoint,
                bid_depth=bid_depth,
                ask_depth=ask_depth,
            )
            self._book_cache[token_id] = (now, snapshot)
            return snapshot
        except Exception as e:
            log.error(f"Failed to fetch order book for {token_id}: {e}")
            return None

    def get_best_bid_ask(self, token_id: str) -> tuple[Decimal, Decimal] | None:
        """Return (best_bid, best_ask) from cached order book."""
        try:
            snapshot = self.get_order_book(token_id)
            if snapshot:
                return snapshot.best_bid, snapshot.best_ask
            return None
        except Exception as e:
            log.error(f"Error getting best bid/ask for {token_id}: {e}")
            return None

    def get_midpoint(self, token_id: str) -> Decimal | None:
        """Fetch midpoint price for a token."""
        try:
            resp = self.client.get_midpoint(token_id)
            mid = resp.get("mid", 0)
            return Decimal(str(mid)) if mid is not None else None
        except Exception as e:
            log.error(f"Failed to fetch midpoint for {token_id}: {e}")
            return None

    # ── Order Management (L2) ─────────────────────────────────────

    def place_limit_order(
        self,
        token_id: str,
        side: str,
        price: Price,
        size: Quantity,
    ) -> TradeResult:
        """Place a GTC limit order via Polymarket CLOB V2.

        Args:
            token_id: Polymarket conditional token ID.
            side: "BUY" or "SELL".
            price: Limit price in [0.00, 1.00].
            size: Order size in conditional tokens.
        """
        try:
            tick_size = self._get_tick_size(token_id)
            neg_risk = self.client.get_neg_risk(token_id)

            # py-clob-client-v2 uses floats internally for signing.
            # Nautilus types are converted at the last moment.
            order_args = OrderArgsV2(
                token_id=token_id,
                price=float(price),
                size=float(size),
                side=side,
                expiration=0,        # 0 = no expiry (GTC)
                builder_code="",
                metadata="",
            )
            options = PartialCreateOrderOptions(
                tick_size=tick_size,
                neg_risk=neg_risk,
            )

            resp = self.client.create_and_post_order(
                order_args=order_args,
                options=options,
                order_type=OrderType.GTC,
            )
            order_id = resp.get("orderID") if isinstance(resp, dict) else None
            log.info(f"Order placed: {side} {size}@{price} on {token_id} → {order_id}")
            return TradeResult(success=True, order_id=order_id)

        except Exception as e:
            log.error(f"Order failed: {side} {size}@{price} on {token_id}: {e}")
            return TradeResult(success=False, error=str(e))

    def cancel_all_orders(self) -> bool:
        """Cancel all open orders. Returns True on success."""
        try:
            self.client.cancel_all()
            log.info("All orders cancelled")
            return True
        except Exception as e:
            log.error(f"Failed to cancel all orders: {e}")
            return False

    # ── Internal ──────────────────────────────────────────────────

    def _get_tick_size(self, token_id: str) -> str:
        if token_id not in self._tick_size_cache:
            self._tick_size_cache[token_id] = self.client.get_tick_size(token_id)
        return self._tick_size_cache[token_id]
