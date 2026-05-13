import asyncio
import contextlib
import json
import logging
from collections.abc import Coroutine
from concurrent.futures import CancelledError as ConcurrentCancelledError
from concurrent.futures import Future as ConcurrentFuture
from typing import Any

import websockets

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.data import BookOrder, DataType
from nautilus_trader.model.enums import BookType, OrderSide
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity

log = logging.getLogger(__name__)


class PolymarketWSSActor(Actor):
    """
    Custom Actor to bridge Polymarket CLOB WSS to Nautilus OrderBooks.

    Subscribes to the 'market' channel and publishes Nautilus OrderBook
    snapshots to the MessageBus for the strategy to consume.
    """

    def __init__(self, asset_ids: list[str]):
        super().__init__()
        self.asset_ids = asset_ids
        self.url = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
        self._books: dict[str, OrderBook] = {}
        self._running = False
        self._ws = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._connect_task: asyncio.Task[None] | ConcurrentFuture[None] | None = None
        self._sub_queue: asyncio.Queue = asyncio.Queue()

    @staticmethod
    def _subscription_message(asset_ids: list[str]) -> dict[str, list[str] | str]:
        """Build the CLOB market-channel subscription payload."""
        return {"type": "market", "assets_ids": asset_ids}

    def set_assets(self, asset_ids: list[str]):
        """Update the target assets and trigger a new subscription if connected."""
        if set(asset_ids) == set(self.asset_ids):
            return

        self.asset_ids = asset_ids
        self.log.info(f"Updating Polymarket WSS subscription: {asset_ids}")
        if self._running:
            if self._ws:
                self._queue_subscription(asset_ids)
            else:
                self._reconnect()

    def on_start(self):
        """Start the WSS connection task."""
        self._running = True
        with contextlib.suppress(RuntimeError):
            self._loop = asyncio.get_running_loop()
        if self.asset_ids:
            self._reconnect()
        self.log.info(f"PolymarketWSSActor started for assets: {self.asset_ids}")

    def _queue_subscription(self, asset_ids: list[str]) -> None:
        """Queue a subscription update from either the event loop or a timer thread."""
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            self._sub_queue.put_nowait(asset_ids)
            return

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is loop:
            self._sub_queue.put_nowait(asset_ids)
        else:
            loop.call_soon_threadsafe(self._sub_queue.put_nowait, asset_ids)

    def _schedule_coro(
        self,
        coro: Coroutine[Any, Any, None],
    ) -> asyncio.Task[None] | ConcurrentFuture[None] | None:
        """Schedule a coroutine from the actor loop or a Nautilus callback thread."""
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        loop = running_loop or self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            coro.close()
            self.log.warning("Polymarket WSS reconnect skipped: no running event loop")
            return None

        if running_loop is loop:
            return loop.create_task(coro)
        return asyncio.run_coroutine_threadsafe(coro, loop)

    def _clear_connect_task(self, future) -> None:
        """Clear finished connection handles and consume unexpected exceptions."""
        if self._connect_task is future:
            self._connect_task = None
        try:
            exc = future.exception()
        except (asyncio.CancelledError, ConcurrentCancelledError):
            return
        if exc is not None and self._running:
            self.log.error(f"Polymarket WSS task failed: {exc}")

    def _reconnect(self):
        """Trigger a reconnection attempt via asyncio task."""
        if not self._running:
            return
        if self._connect_task and not self._connect_task.done():
            return
        task = self._schedule_coro(self._connect_wss())
        if task is not None:
            task.add_done_callback(self._clear_connect_task)
            self._connect_task = task

    async def shutdown(self):
        """Close the websocket task explicitly before the Nautilus loop stops."""
        self._running = False

        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

        task = self._connect_task
        if task and not task.done():
            task.cancel()
            if isinstance(task, asyncio.Task):
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            else:
                with contextlib.suppress(asyncio.CancelledError, ConcurrentCancelledError):
                    await asyncio.wrap_future(task)

        self._connect_task = None
        self._ws = None

    async def _connect_wss(self):
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        try:
            async with websockets.connect(
                self.url, additional_headers=headers
            ) as ws:
                self._ws = ws
                # 1. Subscribe to market channel
                await ws.send(json.dumps(self._subscription_message(self.asset_ids)))
                self.log.info(f"Subscribed to assets: {self.asset_ids}")

                # 2. Start subscription updates and heartbeat loops.
                sub_task = asyncio.create_task(self._listen_for_subs(ws))
                heartbeat_task = asyncio.create_task(self._heartbeat_loop(ws))

                try:
                    # 3. Process messages
                    async for message in ws:
                        if message == "PONG":
                            continue
                        try:
                            data = json.loads(message)
                            self._handle_message(data)
                        except json.JSONDecodeError:
                            self.log.debug(f"Received non-JSON message: {message}")
                            continue
                finally:
                    sub_task.cancel()
                    heartbeat_task.cancel()
                    await asyncio.gather(
                        sub_task,
                        heartbeat_task,
                        return_exceptions=True,
                    )
                    self._ws = None

        except asyncio.CancelledError:
            raise
        except Exception as e:
            message = str(e)
            is_expected_disconnect = (
                e.__class__.__name__.startswith("ConnectionClosed")
                or "no close frame" in message.lower()
            )
            if self._running and is_expected_disconnect:
                self.log.warning(f"Polymarket WSS disconnected ({message}); reconnecting")
            else:
                self.log.error(f"Polymarket WSS Error: {message}")
            self._ws = None
            if self._running:
                self._schedule_coro(self._delayed_reconnect())
        finally:
            if self._connect_task is asyncio.current_task():
                self._connect_task = None

    async def _heartbeat_loop(self, ws):
        """Send market-channel heartbeat pings while connected."""
        while self._running and self._ws is ws:
            await asyncio.sleep(10)
            try:
                await ws.send("PING")
            except Exception:
                break

    async def _delayed_reconnect(self):
        await asyncio.sleep(5)
        if self._running:
            self._reconnect()

    async def _listen_for_subs(self, ws):
        """Listen for dynamic subscription updates while connection is active."""
        while self._running:
            try:
                asset_ids = await self._sub_queue.get()
                await ws.send(json.dumps(self._subscription_message(asset_ids)))
                self.log.info(f"Dynamically subscribed to assets: {asset_ids}")
            except Exception:
                break

    def _handle_message(self, data: Any):
        """Handle incoming WSS messages."""
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and "asset_id" in item:
                    self._process_book_event(item)
            return

        if not isinstance(data, dict):
            return

        event_type = data.get("event_type")

        if event_type == "book":
            self._process_book_event(data)
        elif "price_changes" in data:
            for change in data.get("price_changes", []):
                asset_id = change.get("asset_id")
                if asset_id in self.asset_ids:
                    self.log.debug(f"Price change for {asset_id}")
        elif "event_type" not in data and "asset_id" in data:
            self._process_book_event(data)

    def _timestamp_ns(self) -> int:
        """Return current nanosecond timestamp from the Nautilus clock.

        Extracted as a Python method so tests can monkeypatch it without
        needing to replace the Cython-backed `clock` property.
        """
        return self.clock.timestamp_ns()

    def _process_book_event(self, event: dict):
        """Helper to parse a book object and publish to Nautilus."""
        asset_id = event.get("asset_id")
        bids = event.get("bids", [])
        asks = event.get("asks", [])

        if not asset_id:
            return

        inst_id = InstrumentId.from_str(f"{asset_id}.POLY")

        if inst_id not in self._books:
            self._books[inst_id] = OrderBook(inst_id, BookType.L2_MBP)

        book = self._books[inst_id]
        now_ns = self._timestamp_ns()
        book.clear(now_ns)

        for b in bids:
            order = BookOrder(
                OrderSide.BUY,
                Price.from_str(b["price"]),
                Quantity.from_str(b["size"]),
                0,
            )
            book.add(order, now_ns)
        for a in asks:
            order = BookOrder(
                OrderSide.SELL,
                Price.from_str(a["price"]),
                Quantity.from_str(a["size"]),
                0,
            )
            book.add(order, now_ns)

        self.publish_data(DataType(OrderBook), book)
        self.log.debug(
            f"Published OrderBook for {inst_id} (Bids: {len(bids)}, Asks: {len(asks)})"
        )

    def on_stop(self):
        self._running = False
        if self._connect_task and not self._connect_task.done():
            self._connect_task.cancel()
        self.log.info("PolymarketWSSActor stopped.")
