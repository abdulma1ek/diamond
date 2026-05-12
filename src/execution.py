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
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast

import urllib3

from py_clob_client_v2.client import ClobClient
from py_clob_client_v2.clob_types import (
    ApiCreds,
    AssetType,
    BalanceAllowanceParams,
    OrderArgsV2,
    OrderType,
    PartialCreateOrderOptions,
)
from py_clob_client_v2.constants import POLYGON
from nautilus_trader.model.objects import Price, Quantity

from src.pricing import fee_rate_from_bps, polymarket_fee

log = logging.getLogger(__name__)

# Polymarket mainnet CLOB V2 endpoint
CLOB_HOST: str = "https://clob.polymarket.com"

# pUSD collateral token (Polygon mainnet, post V2 cutover 2026-04-28)
PUSD_CONTRACT: str = "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB"

TickSize = Literal["0.1", "0.01", "0.001", "0.0001"]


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
class OrderBookDiagnostic:
    """Order book fetch result plus the reason it can or cannot be traded."""

    status: str
    token_id: str
    snapshot: OrderBookSnapshot | None = None
    error: str | None = None
    cached: bool = False
    bid_levels: int = 0
    ask_levels: int = 0
    bid_depth: Decimal = Decimal("0")
    ask_depth: Decimal = Decimal("0")

    @property
    def ok(self) -> bool:
        return self.snapshot is not None and self.status in {"ok", "ok_thin_bid"}


@dataclass(frozen=True)
class TradeResult:
    """Result of an order submission."""

    success: bool
    order_id: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class FeeParameters:
    """Dynamic CLOB fee parameters for one token/market."""

    fee_rate: Decimal
    fee_exponent: Decimal
    fee_rate_bps: int | None = None
    source: str = "unknown"


@dataclass(frozen=True)
class BalanceAllowance:
    """Collateral balance and allowance returned by the CLOB API."""

    balance: Decimal
    allowance: Decimal
    raw: dict[str, Any]


@dataclass(frozen=True)
class LivePreflightResult:
    """Result of live-trading readiness checks."""

    ready: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    collateral: BalanceAllowance | None = None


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
        signature_type: int | None = None,
        funder: str | None = None,
    ) -> None:
        creds = None
        has_api_creds = bool(api_key and api_secret and api_passphrase)
        if api_key and api_secret and api_passphrase:
            creds = ApiCreds(
                api_key=api_key,
                api_secret=api_secret,
                api_passphrase=api_passphrase,
            )

        self.client = ClobClient(
            host=host,
            chain_id=chain_id,
            key=cast(Any, private_key),
            creds=cast(Any, creds),
            signature_type=cast(Any, signature_type),
            funder=cast(Any, funder),
        )

        proxy = _proxy_url()
        session = getattr(self.client, "session", None)
        if proxy and session is not None:
            session.proxies = {"http": proxy, "https": proxy}
            session.verify = _ssl_verify()

        self.rpc_url = rpc_url
        self.chain_id = chain_id
        self.signature_type = signature_type
        self.funder = funder
        self._has_private_key = private_key is not None and private_key.strip() != ""
        self._has_api_creds = has_api_creds
        self._tick_size_cache: dict[str, TickSize] = {}
        self._fee_cache: dict[tuple[str, str | None], FeeParameters] = {}
        self._book_cache: dict[str, tuple[float, OrderBookSnapshot]] = {}
        self._cache_expiry_s: float = 1.0

    # ── Market Data (L0) ──────────────────────────────────────────

    def get_order_book(
        self, token_id: str, force_refresh: bool = False
    ) -> OrderBookSnapshot | None:
        """Fetch order book and return simplified snapshot with short caching."""
        diagnostic = self.get_order_book_diagnostic(
            token_id,
            force_refresh=force_refresh,
        )
        return diagnostic.snapshot if diagnostic.ok else None

    def get_order_book_diagnostic(
        self,
        token_id: str,
        force_refresh: bool = False,
    ) -> OrderBookDiagnostic:
        """Fetch order book and return an actionable status for diagnostics."""
        now = time.time()

        if not force_refresh and token_id in self._book_cache:
            ts, snapshot = self._book_cache[token_id]
            if now - ts < self._cache_expiry_s:
                return OrderBookDiagnostic(
                    status="ok",
                    token_id=token_id,
                    snapshot=snapshot,
                    cached=True,
                    bid_levels=1 if snapshot.best_bid > 0 else 0,
                    ask_levels=1 if snapshot.best_ask > 0 else 0,
                    bid_depth=snapshot.bid_depth,
                    ask_depth=snapshot.ask_depth,
                )

        try:
            book = cast(Any, self.client.get_order_book(token_id))
            bids = _book_levels(book, "bids")
            asks = _book_levels(book, "asks")

            bid_prices = [_level_price(level) for level in bids]
            ask_prices = [_level_price(level) for level in asks]
            bid_depth = sum((_level_size(level) for level in bids), Decimal("0"))
            ask_depth = sum((_level_size(level) for level in asks), Decimal("0"))

            if not bids and not asks:
                return OrderBookDiagnostic(
                    status="empty_book",
                    token_id=token_id,
                    bid_levels=0,
                    ask_levels=0,
                    bid_depth=bid_depth,
                    ask_depth=ask_depth,
                )

            if not asks:
                return OrderBookDiagnostic(
                    status="missing_ask",
                    token_id=token_id,
                    bid_levels=len(bids),
                    ask_levels=0,
                    bid_depth=bid_depth,
                    ask_depth=ask_depth,
                )

            best_bid = max(bid_prices) if bid_prices else Decimal("0")
            best_ask = min(ask_prices)

            if best_ask <= 0 or best_ask >= Decimal("1.0"):
                return OrderBookDiagnostic(
                    status="invalid_ask",
                    token_id=token_id,
                    bid_levels=len(bids),
                    ask_levels=len(asks),
                    bid_depth=bid_depth,
                    ask_depth=ask_depth,
                    error=f"best_ask={best_ask}",
                )

            midpoint = (best_bid + best_ask) / Decimal("2")

            snapshot = OrderBookSnapshot(
                best_bid=best_bid,
                best_ask=best_ask,
                midpoint=midpoint,
                bid_depth=bid_depth,
                ask_depth=ask_depth,
            )
            self._book_cache[token_id] = (now, snapshot)
            return OrderBookDiagnostic(
                status="ok" if bids else "ok_thin_bid",
                token_id=token_id,
                snapshot=snapshot,
                bid_levels=len(bids),
                ask_levels=len(asks),
                bid_depth=bid_depth,
                ask_depth=ask_depth,
            )
        except Exception as e:
            log.error(f"Failed to fetch order book for {token_id}: {e}")
            return OrderBookDiagnostic(
                status=_classify_book_exception(e),
                token_id=token_id,
                error=str(e),
            )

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
            resp = cast(Any, self.client.get_midpoint(token_id))
            mid = resp.get("mid", 0)
            return Decimal(str(mid)) if mid is not None else None
        except Exception as e:
            log.error(f"Failed to fetch midpoint for {token_id}: {e}")
            return None

    def get_fee_parameters(
        self,
        token_id: str,
        condition_id: str | None = None,
    ) -> FeeParameters | None:
        """Fetch dynamic CLOB fee parameters for a token.

        Prefer market info when `condition_id` is available because it exposes
        both the decimal fee rate (`fd.r`) and exponent (`fd.e`). Fall back to
        the token fee-rate endpoint, whose public client method returns basis
        points.
        """
        cache_key = (token_id, condition_id)
        if cache_key in self._fee_cache:
            return self._fee_cache[cache_key]

        try:
            if condition_id:
                market_info = cast(Any, self.client.get_clob_market_info(condition_id))
                fee_data = market_info.get("fd") or {}
                fee_rate = Decimal(str(fee_data.get("r", 0)))
                fee_exponent = Decimal(str(fee_data.get("e", 1)))
                fee_rate_bps = market_info.get("tbf")
                if fee_rate <= 0 and fee_rate_bps is not None:
                    fee_rate = fee_rate_from_bps(int(fee_rate_bps))
                params = FeeParameters(
                    fee_rate=fee_rate,
                    fee_exponent=fee_exponent,
                    fee_rate_bps=int(fee_rate_bps) if fee_rate_bps is not None else None,
                    source="market_info",
                )
            else:
                fee_rate_bps = int(self.client.get_fee_rate_bps(token_id))
                fee_exponent = Decimal(str(self.client.get_fee_exponent(token_id)))
                params = FeeParameters(
                    fee_rate=fee_rate_from_bps(fee_rate_bps),
                    fee_exponent=fee_exponent,
                    fee_rate_bps=fee_rate_bps,
                    source="fee_rate_bps",
                )

            self._fee_cache[cache_key] = params
            return params
        except Exception as e:
            log.error(f"Failed to fetch fee parameters for {token_id}: {e}")
            return None

    def calculate_fee_per_share(
        self,
        token_id: str,
        price: Decimal | Price | float,
        condition_id: str | None = None,
    ) -> Decimal | None:
        """Calculate the current CLOB fee per outcome share for a token."""
        params = self.get_fee_parameters(token_id, condition_id)
        if params is None:
            return None
        return Decimal(
            str(
                float(
                    polymarket_fee(
                        price,
                        fee_rate=params.fee_rate,
                        fee_exponent=params.fee_exponent,
                    )
                )
            )
        )

    def get_collateral_balance_allowance(self) -> BalanceAllowance | None:
        """Return pUSD collateral balance/allowance from the CLOB API."""
        try:
            params = BalanceAllowanceParams(asset_type=cast(Any, AssetType.COLLATERAL))
            raw = cast(dict[str, Any], self.client.get_balance_allowance(params))
            return BalanceAllowance(
                balance=_extract_decimal(raw, ("balance", "collateral_balance")),
                allowance=_extract_decimal(raw, ("allowance", "collateral_allowance")),
                raw=raw,
            )
        except Exception as e:
            log.error(f"Failed to fetch collateral balance/allowance: {e}")
            return None

    def preflight_live_trading(
        self,
        min_pusd_balance: Decimal = Decimal("1"),
    ) -> LivePreflightResult:
        """Check whether this executor is safe to use for live order placement."""
        errors: list[str] = []
        warnings: list[str] = []

        if self.chain_id != POLYGON:
            errors.append(f"POLYMARKET_CHAIN_ID must be {POLYGON}, got {self.chain_id}")
        if not self._has_private_key:
            errors.append("POLYMARKET_PRIVATE_KEY is required for live order signing")
        if not self._has_api_creds:
            errors.append("POLYMARKET_API_KEY/SECRET/PASSPHRASE are required for live order posting")
        if self.signature_type == 3 and not self.funder:
            errors.append("POLYMARKET_FUNDER_ADDRESS is required for POLY_1271/deposit-wallet signing")
        if not self.rpc_url:
            warnings.append("POLYGON_RPC_URL is not set; pUSD wrapping cannot be performed by this process")

        collateral = None
        if not errors:
            collateral = self.get_collateral_balance_allowance()
            if collateral is None:
                errors.append("Could not verify pUSD collateral balance/allowance")
            else:
                if collateral.balance < min_pusd_balance:
                    errors.append(
                        f"pUSD balance {collateral.balance} is below required {min_pusd_balance}"
                    )
                if collateral.allowance <= 0:
                    errors.append("pUSD allowance is zero; call update_balance_allowance or approve before live trading")

        return LivePreflightResult(
            ready=not errors,
            errors=tuple(errors),
            warnings=tuple(warnings),
            collateral=collateral,
        )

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
                side=cast(Any, side),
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
                order_type=cast(Any, OrderType.GTC),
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

    def _get_tick_size(self, token_id: str) -> TickSize:
        if token_id not in self._tick_size_cache:
            self._tick_size_cache[token_id] = cast(
                TickSize, self.client.get_tick_size(token_id)
            )
        return self._tick_size_cache[token_id]


def _extract_decimal(payload: dict[str, Any], keys: tuple[str, ...]) -> Decimal:
    for key in keys:
        if key in payload and payload[key] is not None:
            return Decimal(str(payload[key]))
    return Decimal("0")


def _classify_book_exception(exc: Exception) -> str:
    """Map common CLOB/API failures to stable diagnostic categories."""
    text = str(exc).lower()
    if "rate" in text or "429" in text:
        return "api_rate_limited"
    if "geo" in text or "blocked" in text or "restricted" in text:
        return "api_geoblocked"
    if "401" in text or "unauthorized" in text or "invalid api key" in text:
        return "api_auth_error"
    if "425" in text or "too early" in text or "restart" in text:
        return "api_matching_restart"
    if "timeout" in text or "timed out" in text:
        return "api_timeout"
    return "api_error"


def _book_levels(book: Any, side: str) -> list[Any]:
    if isinstance(book, dict):
        return list(book.get(side) or [])
    return list(getattr(book, side, None) or [])


def _level_price(level: Any) -> Decimal:
    if isinstance(level, dict):
        return Decimal(str(level.get("price", "0")))
    return Decimal(str(level.price))


def _level_size(level: Any) -> Decimal:
    if isinstance(level, dict):
        return Decimal(str(level.get("size", "0")))
    return Decimal(str(level.size))
