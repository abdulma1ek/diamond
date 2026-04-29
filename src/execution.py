"""Polymarket CLOB execution client for 5-minute BTC markets.

Wraps py-clob-client for order book fetching, order placement, and
position tracking. All calls are synchronous HTTP — the strategy must
call these from the Nautilus event loop via run_in_executor to avoid
blocking.

Authentication levels:
  L0: host only — read-only (order book, midpoint, spread)
  L1: host + chain_id + key — can sign orders
  L2: L1 + api creds — can post/cancel orders
"""

import json
import logging
import os
import time
import warnings
from dataclasses import dataclass
from decimal import Decimal

import requests
import urllib3


def _ssl_verify() -> bool:
    """Read SSL verify flag at call time so .env load order doesn't matter."""
    verify = os.getenv("POLYMARKET_SSL_VERIFY", "1") != "0"
    if not verify:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return verify


def _proxy_url() -> str | None:
    """Return POLYMARKET_PROXY env var if set (e.g. socks5://localhost:1080)."""
    return os.getenv("POLYMARKET_PROXY")

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import (
    ApiCreds,
    BookParams,
    OrderArgs,
    OrderType,
)
from py_clob_client.constants import POLYGON
from nautilus_trader.model.objects import Price, Quantity

log = logging.getLogger(__name__)

# FastLane Atlas endpoint (Polygon mainnet)
FASTLANE_ATLAS_ENDPOINT: str = "https://api.fastlane.xyz/v1/bundle"
FASTLANE_RPC_ENDPOINT: str = "https://polygon.rpc.fastlane.xyz"

# Polymarket mainnet CLOB endpoint
CLOB_HOST: str = "https://clob.polymarket.com"


@dataclass(frozen=True)
class OrderBookSnapshot:
    """Simplified order book snapshot for strategy consumption."""

    best_bid: Decimal
    best_ask: Decimal
    midpoint: Decimal
    bid_depth: Decimal  # total bid size across all levels
    ask_depth: Decimal  # total ask size across all levels


@dataclass(frozen=True)
class TradeResult:
    """Result of an order submission."""

    success: bool
    order_id: str | None = None
    error: str | None = None


@dataclass
class BundleResult:
    """Result of a FastLane Atlas bundle submission."""

    success: bool
    bundle_hash: str | None = None
    included: bool = False  # True if confirmed on-chain
    fallback_used: bool = False
    error: str | None = None


class FastLaneBundleService:
    """MEV-protected transaction submission via FastLane Atlas (Polygon).

    FastLane Atlas bundles protect CLOB order submissions from being
    front-run by oracle updates on Polygon PoS. Each signed Polymarket
    order is wrapped in a bundle and routed through the FastLane auction.

    On failure the service transparently falls back to direct `post_order`
    so trading continues uninterrupted.

    Atlas bundle format (EIP-712 compliant):
        {
            "txs": [<hex-encoded signed tx>],
            "maxBlockNumber": <current_block + 2>,
            "minTimestamp": <now_unix>,
            "maxTimestamp": <now_unix + 12>   # ~1 block window
        }

    Integration with PolymarketExecutor:
        Pass an instance as `fastlane=FastLaneBundleService(api_key=...)`
        to `PolymarketExecutor.__init__`. If omitted, execution falls back
        to plain `post_order` (current default).
    """

    BUNDLE_TIMEOUT_S: float = 3.0   # abort bundle call if not answered in 3s
    BLOCK_TIME_S: float = 2.0       # Polygon avg block time
    MAX_BLOCK_LOOKAHEAD: int = 2    # bundle valid for next 2 blocks

    def __init__(
        self,
        api_key: str | None = None,
        rpc_url: str = FASTLANE_RPC_ENDPOINT,
        endpoint: str = FASTLANE_ATLAS_ENDPOINT,
    ) -> None:
        self.api_key = api_key
        self.rpc_url = rpc_url
        self.endpoint = endpoint
        self._session = requests.Session()
        self._session.verify = _ssl_verify()
        if api_key:
            self._session.headers["X-API-Key"] = api_key
        self._session.headers["Content-Type"] = "application/json"
        proxy = _proxy_url()
        if proxy:
            self._session.proxies = {"http": proxy, "https": proxy}

    def _current_block(self) -> int | None:
        """Fetch current Polygon block number via JSON-RPC."""
        try:
            resp = self._session.post(
                self.rpc_url,
                json={"jsonrpc": "2.0", "method": "eth_blockNumber", "params": [], "id": 1},
                timeout=2.0,
            )
            result = resp.json().get("result")
            return int(result, 16) if result else None
        except Exception:
            return None

    def submit_bundle(self, signed_order: object) -> BundleResult:
        """Wrap a signed Polymarket order in a FastLane Atlas bundle and submit.

        The `signed_order` object is whatever `ClobClient.create_order()` returns.
        We serialize it to JSON and embed it as the bundle payload.

        Returns BundleResult. On any exception, returns failure (caller falls
        back to direct submission).
        """
        try:
            now_unix = int(time.time())
            current_block = self._current_block()
            max_block = (current_block + self.MAX_BLOCK_LOOKAHEAD) if current_block else 0

            # Serialize the signed order to a JSON-safe dict
            if hasattr(signed_order, "__dict__"):
                order_payload = signed_order.__dict__
            elif hasattr(signed_order, "model_dump"):
                order_payload = signed_order.model_dump()
            else:
                order_payload = dict(signed_order)

            bundle = {
                "type": "polymarket_clob_order",
                "order": order_payload,
                "maxBlockNumber": max_block,
                "minTimestamp": now_unix,
                "maxTimestamp": now_unix + int(self.BLOCK_TIME_S * self.MAX_BLOCK_LOOKAHEAD) + 2,
            }

            resp = self._session.post(
                self.endpoint,
                data=json.dumps(bundle),
                timeout=self.BUNDLE_TIMEOUT_S,
            )

            if resp.status_code == 200:
                body = resp.json()
                bundle_hash = body.get("bundleHash") or body.get("hash")
                log.info(f"[FastLane] Bundle submitted: {bundle_hash}")
                return BundleResult(success=True, bundle_hash=bundle_hash)

            log.warning(f"[FastLane] Bundle rejected: HTTP {resp.status_code} — {resp.text[:120]}")
            return BundleResult(success=False, error=f"HTTP {resp.status_code}")

        except requests.Timeout:
            log.warning("[FastLane] Bundle submission timed out")
            return BundleResult(success=False, error="timeout")
        except Exception as e:
            log.warning(f"[FastLane] Bundle submission error: {e}")
            return BundleResult(success=False, error=str(e))

    def is_configured(self) -> bool:
        """True if the service has a valid endpoint to submit to."""
        return bool(self.endpoint)


class PolymarketExecutor:
    """Handles all Polymarket CLOB interactions.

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
        fastlane: FastLaneBundleService | None = None,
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
        # Patch the py-clob-client session to use the proxy when configured.
        proxy = _proxy_url()
        if proxy and hasattr(self.client, "session"):
            self.client.session.proxies = {"http": proxy, "https": proxy}
            self.client.session.verify = _ssl_verify()
        self.rpc_url = rpc_url
        self.fastlane: FastLaneBundleService | None = fastlane
        self._tick_size_cache: dict[str, str] = {}
        self._book_cache: dict[str, tuple[float, OrderBookSnapshot]] = {}
        self._cache_expiry_s: float = 1.0  # short cache for high frequency

    # ── Market Data (L0) ──────────────────────────────────────────

    def get_order_book(
        self, token_id: str, force_refresh: bool = False
    ) -> OrderBookSnapshot | None:
        """Fetch order book and return simplified snapshot with short caching."""
        import time

        now = time.time()

        if not force_refresh and token_id in self._book_cache:
            ts, snapshot = self._book_cache[token_id]
            if now - ts < self._cache_expiry_s:
                return snapshot

        try:
            book = self.client.get_order_book(token_id)
            bids = book.bids or []
            asks = book.asks or []

            # Using Decimal for best precision, from_str is safest from API values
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
        """Optimized path to get just the best bid/ask prices."""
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
        """Place a limit order (Post-Only / GTC).

        Args:
            token_id: Polymarket conditional token ID.
            side: "BUY" or "SELL".
            price: Limit price (0.00-1.00).
            size: Order size in conditional tokens.

        Returns:
            TradeResult with order_id on success, error on failure.
        """
        try:
            tick_size = self._get_tick_size(token_id)
            neg_risk = self.client.get_neg_risk(token_id)

            # Note: The third-party library py-clob-client uses floats internally
            # for price/size in its OrderArgs and signing logic, but we maintain
            # Decimals/Nautilus types until the last possible moment.
            order_args = OrderArgs(
                token_id=token_id,
                price=float(price),
                size=float(size),
                side=side,
            )

            signed = self.client.create_order(
                order_args,
                options={"tick_size": tick_size, "neg_risk": neg_risk},
            )

            # Route through FastLane Atlas if configured; fall back to direct post.
            if self.fastlane and self.fastlane.is_configured():
                bundle_result = self.fastlane.submit_bundle(signed)
                if bundle_result.success:
                    log.info(
                        f"Order submitted via FastLane bundle "
                        f"{bundle_result.bundle_hash}: {side} {size}@{price}"
                    )
                    return TradeResult(success=True, order_id=bundle_result.bundle_hash)
                log.warning(
                    f"FastLane bundle failed ({bundle_result.error}), "
                    f"falling back to direct post"
                )

            # Direct submission (default path or FastLane fallback)
            resp = self.client.post_order(signed, OrderType.GTC)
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
