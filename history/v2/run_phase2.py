import asyncio
import os
import sys

from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory
from nautilus_trader.live.node import TradingNode
from nautilus_trader.trading.config import StrategyConfig

from src.config import get_trading_config, get_polymarket_executor
from src.risk import RiskManager
from src.strategy import SignalGenerationStrategy

from dotenv import load_dotenv

load_dotenv()


async def main():
    if not os.getenv("BINANCE_API_KEY") or not os.getenv("BINANCE_API_SECRET"):
        print("Error: BINANCE_API_KEY and/or BINANCE_API_SECRET not found in .env")
        sys.exit(1)

    print("--- Starting NautilusTrader: 5-Min BTC Signal + Execution ---")

    # Polymarket executor (L0 read-only if no creds, L2 full trading if set)
    executor = get_polymarket_executor()

    # Polymarket 5-min BTC token ID (set via env or hardcode for specific market)
    token_id = os.getenv("POLYMARKET_BTC_TOKEN_ID")
    if not token_id:
        print(
            "Warning: POLYMARKET_BTC_TOKEN_ID not set — execution disabled, signals only"
        )

    config = get_trading_config()
    node = TradingNode(config=config)
    node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)

    # Risk manager: 10% daily drawdown, Kelly capped at 0.1 ETH, 3s heartbeat
    risk_manager = RiskManager()

    strategy_config = StrategyConfig(strategy_id="SIG-001")
    strategy = SignalGenerationStrategy(
        config=strategy_config,
        executor=executor,
        polymarket_token_id=token_id,
        risk_manager=risk_manager,
    )

    node.build()
    node.trader.add_strategy(strategy)

    try:
        node_task = asyncio.create_task(node.run_async())
        print("Node running. Listening for data for 120 seconds...")
        await asyncio.sleep(120)
        print("120 seconds elapsed. Stopping node...")
    except Exception as e:
        print(f"An error occurred: {e}")
    finally:
        if executor:
            executor.cancel_all_orders()
        await node.stop_async()
        node_task.cancel()
        node.dispose()
        print("--- Complete ---")


if __name__ == "__main__":
    asyncio.run(main())
