import json
import logging
import asyncio
import websockets
from decimal import Decimal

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
        self._sub_queue: asyncio.Queue = asyncio.Queue()

    def set_assets(self, asset_ids: list[str]):
        """Update the target assets and trigger a new subscription if connected."""
        if set(asset_ids) == set(self.asset_ids):
            return

        self.asset_ids = asset_ids
        self.log.info(f"Updating Polymarket WSS subscription: {asset_ids}")
        if self._running:
            self._sub_queue.put_nowait(asset_ids)

    def on_start(self):
        """Start the WSS connection task."""
        self._running = True
        asyncio.create_task(self._connect_wss())
        self.log.info(f"PolymarketWSSActor started for assets: {self.asset_ids}")

    async def _connect_wss(self):
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        while self._running:
            try:
                # Ensure asset_ids are present before connecting
                if not self.asset_ids:
                    await asyncio.sleep(1)
                    continue

                async with websockets.connect(
                    self.url, additional_headers=headers
                ) as ws:
                    self._ws = ws
                    # 1. Subscribe to market channel
                    sub_msg = {"type": "market", "assets_ids": self.asset_ids}
                    await ws.send(json.dumps(sub_msg))
                    self.log.info(f"Subscribed to assets: {self.asset_ids}")

                    # 2. Start PING loop and SUB listener
                    ping_task = asyncio.create_task(self._heartbeat(ws))
                    sub_task = asyncio.create_task(self._listen_for_subs(ws))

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

                    ping_task.cancel()
                    sub_task.cancel()
                    self._ws = None

            except Exception as e:
                self.log.error(f"Polymarket WSS Error: {e}")
                self._ws = None
                await asyncio.sleep(5)  # Reconnect backoff

    async def _listen_for_subs(self, ws):
        """Listen for dynamic subscription updates while connection is active."""
        while self._running:
            try:
                asset_ids = await self._sub_queue.get()
                sub_msg = {"type": "market", "assets_ids": asset_ids}
                await ws.send(json.dumps(sub_msg))
                self.log.info(f"Dynamically subscribed to assets: {asset_ids}")
            except:
                break

    async def _heartbeat(self, ws):
        """Send PING every 10 seconds per Polymarket spec."""
        while self._running:
            try:
                await ws.send("PING")
                await asyncio.sleep(10)
            except:
                break

    def _handle_message(self, data: any):
        """Handle incoming WSS messages. Polymarket sends a list of events."""
        # self.log.info(f"WSS RECEIVED: {str(data)[:200]}") # Temporary verbose log

        if isinstance(data, list):
            # Initial snapshot is often a list of objects without event_type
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
            # Handle incremental updates
            for change in data.get("price_changes", []):
                asset_id = change.get("asset_id")
                if asset_id in self.asset_ids:
                    # We trigger a REST refresh for now to be safe,
                    # or we could apply the delta. For now, let's just log.
                    self.log.debug(f"Price change for {asset_id}")
        elif "event_type" not in data and "asset_id" in data:
            # Some messages might not have event_type but have asset_id (like snapshots)
            self._process_book_event(data)

    def _process_book_event(self, event: dict):
        """Helper to parse a book object and publish to Nautilus."""
        asset_id = event.get("asset_id")
        bids = event.get("bids", [])
        asks = event.get("asks", [])

        if not asset_id:
            return

        # Map to Nautilus InstrumentId
        inst_id = InstrumentId.from_str(f"{asset_id}.POLY")

        if inst_id not in self._books:
            self._books[inst_id] = OrderBook(inst_id, BookType.L2_MBP)

        book = self._books[inst_id]
        try:
            now_ns = self.clock.timestamp_ns()
        except:
            import time

            now_ns = time.time_ns()

        book.clear(now_ns)  # Full snapshot update

        for b in bids:
            order = BookOrder(
                OrderSide.BUY,
                Price.from_str(b["price"]),
                Quantity.from_str(b["size"]),
                0,  # order_id
            )
            book.add(order, now_ns)
        for a in asks:
            order = BookOrder(
                OrderSide.SELL,
                Price.from_str(a["price"]),
                Quantity.from_str(a["size"]),
                0,  # order_id
            )
            book.add(order, now_ns)

        # Publish to Nautilus DataEngine via MessageBus
        self.publish_data(DataType(OrderBook), book)
        self.log.info(
            f"Published OrderBook for {inst_id} (Bids: {len(bids)}, Asks: {len(asks)})"
        )

    def on_stop(self):
        self._running = False
        self.log.info("PolymarketWSSActor stopped.")
