"""Paper trading runner — live data, real Polymarket prices, simulated balance.

Connects to Binance Futures for real-time signals and fetches live
YES/NO prices from Polymarket's rotating 5-min BTC markets.
Token IDs are resolved dynamically each window — no static config needed.

No real orders are placed. No real money is risked.

Usage:
    uv run python run_paper.py
    uv run python run_paper.py --balance 10 --duration 3600
    uv run python run_paper.py --balance 10 --duration 0    # run indefinitely
"""

import argparse
import atexit
import asyncio
import fcntl
import json
import os
import signal
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from collections.abc import Awaitable, Callable
from pathlib import Path

# Load .env FIRST — before any src.* imports so POLYMARKET_SSL_VERIFY
# is available when module-level code in those modules reads it.
from dotenv import load_dotenv
load_dotenv()


_RUN_LOCK_PATH = Path("logs") / "runs" / "paper_run.lock"

# Patch global requests defaults for SSL and proxy when on restricted networks.
# This covers py-clob-client's internal Session calls which we can't reach directly.
_ssl_off = os.getenv("POLYMARKET_SSL_VERIFY", "1") == "0"
_proxy = os.getenv("POLYMARKET_PROXY", "").strip()
if _ssl_off or _proxy:
    import urllib3
    import requests
    if _ssl_off:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    _orig_send = requests.Session.send
    def _send_patched(self, request, **kwargs):
        if _ssl_off:
            kwargs.setdefault("verify", False)
        if _proxy and not kwargs.get("proxies"):
            kwargs.setdefault("proxies", {"http": _proxy, "https": _proxy})
        return _orig_send(self, request, **kwargs)
    requests.Session.send = _send_patched


def _has_env(name: str) -> bool:
    return bool(os.getenv(name, "").strip())


class PaperRunAlreadyRunning(RuntimeError):
    """Raised when another paper runner already owns the shared logs."""


class _SinglePaperRunLock:
    """Advisory process lock for paper runs that share dashboard log files."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = None

    def acquire(self, *, run_id: str, argv: list[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lock_file.seek(0)
            detail = _format_lock_holder(lock_file.read().strip())
            lock_file.close()
            raise PaperRunAlreadyRunning(
                f"Another paper run is already active{detail}. "
                "Stop it before starting a new one."
            ) from exc

        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "run_id": run_id,
                    "argv": argv,
                    "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
                },
                sort_keys=True,
            )
        )
        lock_file.write("\n")
        lock_file.flush()
        os.fsync(lock_file.fileno())
        self._file = lock_file

    def release(self) -> None:
        if self._file is None:
            return
        try:
            fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None


def _format_lock_holder(raw: str) -> str:
    if not raw:
        return " (lock metadata unavailable)"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return " (lock metadata unreadable)"

    pid = data.get("pid", "unknown")
    run_id = data.get("run_id", "unknown")
    acquired_at = data.get("acquired_at_utc", "unknown")
    return f" (pid={pid}, run_id={run_id}, acquired_at_utc={acquired_at})"


def _print_live_preflight(executor, min_balance: Decimal) -> dict:
    result = executor.preflight_live_trading(min_pusd_balance=min_balance)
    print("  Live preflight:    READY" if result.ready else "  Live preflight:    NOT READY (paper demo unaffected)")
    for warning in result.warnings:
        print(f"                     WARN: {warning}")
    for error in result.errors:
        print(f"                     ERR:  {error}")
    if result.collateral:
        print(
            f"                     pUSD balance={result.collateral.balance} "
            f"allowance={result.collateral.allowance}"
        )
    return {
        "ready": result.ready,
        "errors": list(result.errors),
        "warnings": list(result.warnings),
        "pusd_balance": float(result.collateral.balance) if result.collateral else None,
        "pusd_allowance": float(result.collateral.allowance) if result.collateral else None,
    }


def _print_fee_snapshot(executor, current) -> dict:
    if current is None:
        print("  Fee snapshot:      pending (no market resolved yet)")
        return {"status": "pending"}

    yes_fee = executor.get_fee_parameters(
        current.yes_token_id,
        condition_id=current.condition_id,
    )
    no_fee = executor.get_fee_parameters(
        current.no_token_id,
        condition_id=current.condition_id,
    )

    if yes_fee is None or no_fee is None:
        print("  Fee snapshot:      unavailable (signals will skip until fetched)")
        return {"status": "unavailable"}

    print(
        "  Fee snapshot:      "
        f"YES rate={yes_fee.fee_rate} exp={yes_fee.fee_exponent} src={yes_fee.source} | "
        f"NO rate={no_fee.fee_rate} exp={no_fee.fee_exponent} src={no_fee.source}"
    )
    return {
        "status": "ok",
        "yes": {
            "fee_rate": float(yes_fee.fee_rate),
            "fee_exponent": float(yes_fee.fee_exponent),
            "source": yes_fee.source,
        },
        "no": {
            "fee_rate": float(no_fee.fee_rate),
            "fee_exponent": float(no_fee.fee_exponent),
            "source": no_fee.source,
        },
    }


def _git_commit() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()
    except Exception:
        return "unknown"


def _market_snapshot(current) -> dict:
    if current is None:
        return {"status": "pending"}
    return {
        "slug": current.slug,
        "question": current.question,
        "strike": current.strike,
        "yes_token_id": current.yes_token_id,
        "no_token_id": current.no_token_id,
        "start_ts": current.start_ts,
        "end_ts": current.end_ts,
        "active": current.active,
        "closed": current.closed,
        "condition_id": current.condition_id,
    }


def _guardrail_snapshot(v3_module) -> dict:
    return {
        "enable_yes_trades": v3_module.ENABLE_YES_TRADES,
        "min_token_price": float(v3_module.MIN_TOKEN_PRICE),
        "max_token_price": float(v3_module.MAX_TOKEN_PRICE),
        "min_edge": float(v3_module.MIN_EDGE),
        "min_adjusted_edge_by_side": {
            side: float(edge)
            for side, edge in v3_module.MIN_ADJUSTED_EDGE_BY_SIDE.items()
        },
        "max_trades_per_hour": v3_module.MAX_TRADES_PER_HOUR,
        "loss_streak_limit": v3_module.LOSS_STREAK_LIMIT,
        "loss_streak_pause_s": v3_module.LOSS_STREAK_PAUSE_S,
        "price_staleness_s": v3_module.POLY_PRICE_STALENESS_NS / 1_000_000_000,
        "settlement_max_close_price_age_s": v3_module.SETTLEMENT_MAX_CLOSE_PRICE_AGE_S,
        "settlement_fallback_max_close_price_age_s": (
            v3_module.SETTLEMENT_FALLBACK_MAX_CLOSE_PRICE_AGE_S
        ),
        "settlement_fallback_min_strike_distance": float(
            v3_module.SETTLEMENT_FALLBACK_MIN_STRIKE_DISTANCE
        ),
        "settlement_fallback_min_strike_distance_usd": float(
            v3_module.SETTLEMENT_FALLBACK_MIN_STRIKE_DISTANCE_USD
        ),
        "strike_init_grace_s": v3_module.STRIKE_INIT_GRACE_S,
    }


def _write_run_manifest(manifest: dict) -> Path:
    runs_dir = Path("logs") / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{manifest['run_id']}_manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return path


def _update_run_manifest(path: Path, updates: dict) -> dict:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        manifest = {}
    manifest.update(updates)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return manifest


def _archive_run_artifacts(run_id: str) -> dict[str, str]:
    runs_dir = Path("logs") / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    sources = {
        "thinking": Path("logs") / "thinking.jsonl",
        "technical": Path("logs") / "technical.jsonl",
        "trades": Path("logs") / "trades.jsonl",
        "state": Path("logs") / "state.json",
    }
    artifacts: dict[str, str] = {}
    for name, source in sources.items():
        if not source.exists():
            continue
        target = runs_dir / f"{run_id}_{name}{source.suffix}"
        shutil.copy2(source, target)
        artifacts[name] = str(target)
    return artifacts


async def _sleep_wall_clock_duration(
    duration_s: int,
    *,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    max_sleep_s: float = 30.0,
) -> None:
    """Wait for a wall-clock duration, capping overshoot after system sleep."""
    deadline = now() + duration_s
    while True:
        remaining_s = deadline - now()
        if remaining_s <= 0:
            return
        await sleep(min(max_sleep_s, remaining_s))


async def _shutdown_step(
    name: str,
    awaitable,
    timeout_s: float,
    *,
    now: Callable[[], float] = time.time,
) -> bool:
    """Run a shutdown awaitable with a bounded timeout."""
    started_at = now()
    try:
        await asyncio.wait_for(awaitable, timeout=timeout_s)
    except asyncio.TimeoutError:
        print(f"  WARN: {name} timed out after {timeout_s:.0f}s")
        return False

    elapsed_s = now() - started_at
    if elapsed_s > timeout_s:
        print(
            f"  WARN: {name} exceeded wall-clock timeout "
            f"({elapsed_s:.1f}s > {timeout_s:.0f}s)"
        )
        return False
    return True


async def main(balance: float, duration: int, live_preflight: bool):
    from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.trading.config import StrategyConfig

    from src.config import get_trading_config, get_polymarket_executor
    from src.polymarket_feed import fetch_current_market
    from src.risk import RiskManager
    from src.log_engine import LogEngine
    from src import v3_strategy

    run_id = datetime.now(timezone.utc).strftime("paper_%Y%m%dT%H%M%SZ")
    paper_run_lock = _SinglePaperRunLock(_RUN_LOCK_PATH)
    paper_run_lock.acquire(run_id=run_id, argv=sys.argv)
    atexit.register(paper_run_lock.release)

    # Polymarket executor (read-only — no orders placed)
    executor = get_polymarket_executor()

    # Check current market
    current = fetch_current_market()

    print("=" * 60)
    print("  5-MIN BTC PREDICTION BOT — PAPER TRADING")
    print("=" * 60)
    print(f"  Starting balance:  ${balance:.2f}")
    if duration > 0:
        print(f"  Duration:          {duration}s ({duration // 60} min)")
    else:
        print("  Duration:          indefinite (Ctrl+C to stop)")
    if _has_env("BINANCE_API_KEY") and _has_env("BINANCE_API_SECRET"):
        print("  Binance data:      BTCUSDT-PERP (live, env credentials present)")
    else:
        print("  Binance data:      BTCUSDT-PERP (live public-data fallback)")
    if executor:
        print("  Polymarket:        CONNECTED (read-only)")
    else:
        print("  Polymarket:        OFFLINE (using model prices)")
    if current:
        print(f"  Current market:    {current.question}")
    else:
        print("  Current market:    (fetching on start...)")
    fee_snapshot = _print_fee_snapshot(executor, current) if executor else {"status": "offline"}
    preflight_snapshot = {"status": "skipped"}
    if live_preflight and executor:
        preflight_snapshot = _print_live_preflight(executor, Decimal(str(balance)))
    elif not live_preflight:
        print("  Live preflight:    skipped by flag (paper demo unaffected)")
    print("  Token resolution:  DYNAMIC (auto-rotates every 5 min)")
    print("  Orders:            SIMULATED ONLY — no real money")
    print("  Dashboard:         streamlit run dashboard.py")
    print("  Logs:              logs/thinking.jsonl (model reasoning)")
    print("                     logs/technical.jsonl (system events)")
    print("                     logs/trades.jsonl (trade ledger)")
    print("=" * 60)
    print()

    manifest = {
        "run_id": run_id,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_commit(),
        "argv": sys.argv,
        "balance": balance,
        "duration_s": duration,
        "mode": "paper",
        "orders": "simulated_only",
        "market": _market_snapshot(current),
        "fee_snapshot": fee_snapshot,
        "live_preflight": preflight_snapshot,
        "guardrails": _guardrail_snapshot(v3_strategy),
        "environment": {
            "binance_keys_present": _has_env("BINANCE_API_KEY") and _has_env("BINANCE_API_SECRET"),
            "polymarket_private_key_present": _has_env("POLYMARKET_PRIVATE_KEY"),
            "polymarket_api_creds_present": (
                _has_env("POLYMARKET_API_KEY")
                and _has_env("POLYMARKET_API_SECRET")
                and _has_env("POLYMARKET_API_PASSPHRASE")
            ),
            "polygon_rpc_present": _has_env("POLYGON_RPC_URL"),
            "polymarket_proxy_present": bool(_proxy),
            "polymarket_ssl_verify": not _ssl_off,
        },
        "log_files": {
            "thinking": "logs/thinking.jsonl",
            "technical": "logs/technical.jsonl",
            "trades": "logs/trades.jsonl",
            "state": "logs/state.json",
            "nautilus": "logs/nautilus.log",
        },
        "process_lock": {
            "path": str(_RUN_LOCK_PATH),
            "pid": os.getpid(),
        },
        "compliance_note": (
            "Paper run only. Choose and verify a compliant live venue path before "
            "real-money order placement."
        ),
    }
    manifest_path = _write_run_manifest(manifest)
    print(f"  Run manifest:      {manifest_path}")

    config = get_trading_config()
    node = TradingNode(config=config)
    node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)

    # V3 Production Infrastructure: Bridge Polymarket WSS to Nautilus
    from src.polymarket_wss import PolymarketWSSActor

    asset_ids = []
    if current:
        asset_ids = [current.yes_token_id, current.no_token_id]

    poly_actor = PolymarketWSSActor(asset_ids=asset_ids)
    node.trader.add_actor(poly_actor)

    decimal_balance = Decimal(str(balance))

    risk_manager = RiskManager()
    risk_manager.on_daily_open(decimal_balance)

    log_engine = LogEngine(clear_on_start=True)
    log_engine.technical(
        "session_start",
        {
            "run_id": run_id,
            "manifest_path": str(manifest_path),
            "balance": balance,
            "duration": duration,
            "polymarket": "connected" if executor else "offline",
            "market": current.question if current else "pending",
            "fee_snapshot": fee_snapshot,
            "live_preflight": preflight_snapshot,
        },
    )

    strategy_config = StrategyConfig(strategy_id="V3-PROD-001")
    strategy = v3_strategy.V3ProductionStrategy(
        config=strategy_config,
        starting_balance=decimal_balance,
        polymarket_executor=executor,
        polymarket_actor=poly_actor,
        risk_manager=risk_manager,
        log_engine=log_engine,
        staleness_panic=False,
    )

    node.build()
    node.trader.add_strategy(strategy)

    node_task = None
    try:
        # run_async blocks forever (awaits engine queue tasks),
        # so launch it as a background task and control duration ourselves.
        if duration > 0:
            strategy.finite_run_deadline_ts = time.time() + duration
        node_task = asyncio.create_task(node.run_async())

        if duration > 0:
            print(f"\nRunning for {duration} seconds...")
            await _sleep_wall_clock_duration(duration)
        else:
            print("\nRunning indefinitely. Press Ctrl+C to stop.")
            stop_event = asyncio.Event()
            loop = asyncio.get_event_loop()
            loop.add_signal_handler(signal.SIGINT, stop_event.set)
            loop.add_signal_handler(signal.SIGTERM, stop_event.set)
            await stop_event.wait()

    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopping...")
    finally:
        await _shutdown_step("Polymarket WSS shutdown", poly_actor.shutdown(), 10.0)

        # Graceful shutdown of the trading node
        await _shutdown_step("Trading node stop", node.stop_async(), 30.0)

        # Stop the background runner task
        if node_task:
            node_task.cancel()
            try:
                # Wait for cancellation to propagate
                await asyncio.wait_for(node_task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass

        node.dispose()

        # Final scoreboard
        print("\n  Demo Metrics:")
        print(f"  Signals evaluated: {strategy.total_signals}")
        print(f"  Paper trades:      {len(strategy.paper.predictions)}")
        print(f"  Trades skipped:    {strategy.trades_skipped}")
        print(f"  Final status:      {strategy._state.engine_status}")
        print()
        print(strategy.paper.get_scoreboard())
        if strategy.paper.predictions:
            print("\n  Full Trade History:")
            print(
                f"  {'#':>3}  {'Dir':3}  {'Result':6}  "
                f"{'Entry':>6}  {'Tokens':>7}  {'Stake':>7}  "
                f"{'BTC Entry':>12}  {'BTC Exit':>12}  {'PnL':>8}"
            )
            print("  " + "-" * 82)
            for i, pred in enumerate(strategy.paper.predictions, 1):
                if pred.settled:
                    result = "WIN" if pred.correct else "LOSS"
                else:
                    result = "PEND"
                print(
                    f"  {i:3d}  {pred.direction:3s}  {result:6s}  "
                    f"${pred.entry_price:.2f}  {pred.num_tokens:7.2f}  "
                    f"${pred.stake:6.2f}  "
                    f"${pred.btc_entry:11,.2f}  ${pred.btc_exit:11,.2f}  "
                    f"${pred.pnl:+7.2f}"
                )
        print()
        artifact_files = _archive_run_artifacts(run_id)
        _update_run_manifest(
            manifest_path,
            {
                "completed_at_utc": datetime.now(timezone.utc).isoformat(),
                "final_status": strategy._state.engine_status,
                "artifact_files": artifact_files,
            },
        )
        print(f"  Run artifacts:     {Path('logs') / 'runs' / run_id}_*.jsonl/json")
        paper_run_lock.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Paper trade 5-min BTC predictions")
    parser.add_argument(
        "--balance", type=float, default=10.0, help="Starting balance in USD"
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=3600,
        help="Run duration in seconds (0 = indefinite)",
    )
    parser.add_argument(
        "--live-preflight",
        action="store_true",
        help="Run read-only pUSD/API readiness checks before the paper demo",
    )
    args = parser.parse_args()

    try:
        asyncio.run(main(args.balance, args.duration, args.live_preflight))
    except PaperRunAlreadyRunning as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)
    except RuntimeError as e:
        if str(e) != "Event loop stopped before Future completed.":
            raise
    except KeyboardInterrupt:
        pass
