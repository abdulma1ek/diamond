"""Post-run analysis helpers for paper calibration sessions."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any


LOG_DIR = Path("logs")


@dataclass
class TradeMetrics:
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    pending: int = 0
    total_pnl: Decimal = Decimal("0")
    win_rate: Decimal = Decimal("0")
    profit_factor: Decimal | None = None
    avg_entry_price: Decimal = Decimal("0")
    avg_edge: Decimal = Decimal("0")


@dataclass
class BucketMetrics:
    label: str
    trades: int = 0
    wins: int = 0
    losses: int = 0
    pnl: Decimal = Decimal("0")
    win_rate: Decimal = Decimal("0")
    profit_factor: Decimal | None = None


def summarize_run(
    logs_dir: Path = LOG_DIR,
    *,
    manifest_path: Path | None = None,
    run_log_path: Path | None = None,
) -> dict[str, Any]:
    """Build a serializable summary from the current paper-run logs."""
    resolved_manifest_path = manifest_path or _manifest_path_from_run_log(run_log_path, logs_dir)
    manifest = (
        _read_json(resolved_manifest_path)
        if resolved_manifest_path
        else _latest_manifest(logs_dir)
    )
    artifacts = _artifact_paths(logs_dir, manifest)
    trades = _read_jsonl(artifacts.get("trades", logs_dir / "trades.jsonl"))
    thinking = _read_jsonl(artifacts.get("thinking", logs_dir / "thinking.jsonl"))
    technical = _read_jsonl(artifacts.get("technical", logs_dir / "technical.jsonl"))
    state = _read_json(artifacts.get("state", logs_dir / "state.json"))

    pairs = _paired_open_settles(trades)
    paper_opens = [event for event in trades if event.get("event") == "open"]
    paper_settles = [event for event in trades if event.get("event") == "settle"]
    shadow_opens = [event for event in trades if event.get("event") == "shadow_open"]
    shadow_settles = [event for event in trades if event.get("event") == "shadow_settle"]

    decision_skips = [
        event
        for event in thinking
        if event.get("phase") == "decision" and event.get("action") == "SKIP"
    ]
    price_failures = [
        event
        for event in technical
        if event.get("event") == "price_lookup"
        and event.get("data", {}).get("status") == "failed"
    ]

    summary = {
        "manifest": manifest,
        "session": _session_summary(technical),
        "final_state": state,
        "paper": _metrics_from_events(paper_opens, paper_settles),
        "shadow_yes": _metrics_from_events(shadow_opens, shadow_settles),
        "breakdowns": {
            "by_side": _bucket_pairs(pairs, lambda open_, _settle: str(open_.get("direction", "unknown"))),
            "by_price": _bucket_pairs(pairs, lambda open_, _settle: _price_bucket(open_.get("entry_price"))),
            "by_edge": _bucket_pairs(pairs, lambda open_, _settle: _edge_bucket(open_.get("edge"))),
            "by_time_left": _bucket_pairs(
                pairs,
                lambda open_, _settle: _time_left_bucket(open_.get("time_left")),
            ),
        },
        "skips": _skip_summary(decision_skips),
        "price_failures": _price_failure_summary(price_failures),
        "settlement": _settlement_summary(technical),
        "strike_initialization": _strike_summary(technical),
        "feed_health": _feed_health_summary(run_log_path),
        "artifact_files": manifest.get("artifact_files", {}),
    }
    return _json_ready(summary)


def render_markdown(summary: dict[str, Any]) -> str:
    """Render the summary as a compact Markdown report."""
    manifest = summary.get("manifest", {})
    paper = summary.get("paper", {})
    shadow = summary.get("shadow_yes", {})
    final_state = summary.get("final_state", {})
    session = summary.get("session", {})
    feed = summary.get("feed_health", {})

    lines = [
        "# Paper Run Summary",
        "",
        f"- Run ID: `{manifest.get('run_id', session.get('run_id', 'unknown'))}`",
        f"- Commit: `{str(manifest.get('git_commit', 'unknown'))[:12]}`",
        f"- Duration target: {_fmt_seconds(manifest.get('duration_s'))}",
        f"- Final status: `{final_state.get('engine_status', 'unknown')}`",
        f"- Equity: ${_fmt_decimal(final_state.get('equity'))} "
        f"(ROI {_fmt_signed(final_state.get('roi_pct'))}%)",
        "",
        "## Paper",
        "",
        _metrics_line(paper),
        "",
        "## YES Shadow",
        "",
        _metrics_line(shadow),
        "",
        "## Top Skips",
        "",
    ]

    top_skips = summary.get("skips", {}).get("by_reason", [])[:8]
    lines.extend(_counter_lines(top_skips))

    lines.extend(["", "## Paper Breakdowns", ""])
    breakdowns = summary.get("breakdowns", {})
    lines.extend(_bucket_table("By side", breakdowns.get("by_side", [])))
    lines.extend([""])
    lines.extend(_bucket_table("By price", breakdowns.get("by_price", [])))
    lines.extend([""])
    lines.extend(_bucket_table("By edge", breakdowns.get("by_edge", [])))
    lines.extend([""])
    lines.extend(_bucket_table("By time left", breakdowns.get("by_time_left", [])))

    price_failures = summary.get("price_failures", {})
    lines.extend(["", "## Price Failures", ""])
    lines.append(f"- Total: {price_failures.get('total', 0)}")
    lines.extend(["", "By issue:"])
    lines.extend(_counter_lines(price_failures.get("by_issue", [])[:8]))
    lines.extend(["", "By phase:"])
    lines.extend(_counter_lines(price_failures.get("by_phase", [])[:8]))
    lines.extend(["", "By direction:"])
    lines.extend(_counter_lines(price_failures.get("by_direction", [])[:8]))

    settlement = summary.get("settlement", {})
    strike = summary.get("strike_initialization", {})
    lines.extend(["", "## Settlement And Strike", ""])
    lines.extend(
        [
            f"- Settlement delays: {settlement.get('delayed', 0)}",
            f"- Shadow settlement delays: {settlement.get('shadow_delayed', 0)}",
            f"- Strike initializations: {strike.get('initialized', 0)}",
            f"- Strike skips: {strike.get('skipped', 0)}",
        ]
    )
    if strike.get("skipped_by_reason"):
        lines.extend(["", "Strike skip reasons:"])
        lines.extend(_counter_lines(strike.get("skipped_by_reason", [])))

    lines.extend(["", "## Feed Health", ""])
    lines.extend(
        [
            f"- Stale warnings: {feed.get('stale_warning_count', 0)}",
            f"- Recovery summaries: {feed.get('recovery_count', 0)}",
            f"- Max latency: {_fmt_decimal(feed.get('max_latency_ms'))}ms",
            f"- Max stale duration: {_fmt_decimal(feed.get('max_stale_for_s'))}s",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize Diamond paper-run logs.")
    parser.add_argument("--logs-dir", default="logs", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--run-log", type=Path)
    parser.add_argument("--output", type=Path, help="Optional path to write the report.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    args = parser.parse_args(argv)

    summary = summarize_run(
        args.logs_dir,
        manifest_path=args.manifest,
        run_log_path=args.run_log,
    )
    output = json.dumps(summary, indent=2) if args.json else render_markdown(summary)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _latest_manifest(logs_dir: Path) -> dict[str, Any]:
    manifest_path = _latest_manifest_path(logs_dir)
    return _read_json(manifest_path) if manifest_path else {}


def _latest_manifest_path(logs_dir: Path) -> Path | None:
    runs_dir = logs_dir / "runs"
    if not runs_dir.exists():
        return None
    manifests = sorted(runs_dir.glob("paper_*_manifest.json"), key=lambda p: p.stat().st_mtime)
    return manifests[-1] if manifests else None


def _manifest_path_from_run_log(run_log_path: Path | None, logs_dir: Path) -> Path | None:
    if run_log_path is None or not run_log_path.exists():
        return None

    manifest_pattern = re.compile(r"Run manifest:\s+(\S+)")
    for line in run_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = manifest_pattern.search(line)
        if not match:
            continue
        return _resolve_logged_path(match.group(1), logs_dir)
    return None


def _artifact_paths(logs_dir: Path, manifest: dict[str, Any]) -> dict[str, Path]:
    artifact_files = manifest.get("artifact_files", {})
    if not isinstance(artifact_files, dict):
        return {}
    paths: dict[str, Path] = {}
    for name, raw_path in artifact_files.items():
        if isinstance(raw_path, str):
            paths[name] = _resolve_logged_path(raw_path, logs_dir)
    return paths


def _resolve_logged_path(raw_path: str, logs_dir: Path) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path

    candidates = [
        path,
        logs_dir / path,
        logs_dir.parent / path,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return logs_dir.parent / path


def _session_summary(technical: Iterable[dict[str, Any]]) -> dict[str, Any]:
    starts = [event for event in technical if event.get("event") == "session_start"]
    if not starts:
        return {}
    data = starts[-1].get("data", {})
    return data if isinstance(data, dict) else {}


def _paired_open_settles(
    trades: Iterable[dict[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    opens: list[dict[str, Any]] = []
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for event in trades:
        event_type = event.get("event")
        if event_type == "open":
            opens.append(event)
        elif event_type == "settle" and opens:
            pairs.append((opens.pop(0), event))
    return pairs


def _metrics_from_events(
    opens: Sequence[dict[str, Any]],
    settles: Sequence[dict[str, Any]],
) -> TradeMetrics:
    total = len(settles)
    wins = sum(1 for event in settles if bool(event.get("correct")))
    losses = total - wins
    pnls = [_decimal(event.get("pnl")) for event in settles]
    win_pnl = sum((pnl for pnl in pnls if pnl > 0), Decimal("0"))
    loss_pnl = sum((pnl for pnl in pnls if pnl < 0), Decimal("0"))
    entry_prices = [_decimal(event.get("entry_price")) for event in opens]
    edges = [_decimal(event.get("edge")) for event in opens]

    return TradeMetrics(
        total_trades=total,
        wins=wins,
        losses=losses,
        pending=max(0, len(opens) - total),
        total_pnl=sum(pnls, Decimal("0")),
        win_rate=_ratio_pct(wins, total),
        profit_factor=(win_pnl / abs(loss_pnl)) if loss_pnl < 0 else None,
        avg_entry_price=_average(entry_prices),
        avg_edge=_average(edges),
    )


def _bucket_pairs(
    pairs: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    label_for: Callable[[dict[str, Any], dict[str, Any]], str],
) -> list[BucketMetrics]:
    buckets: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    for open_, settle in pairs:
        buckets[label_for(open_, settle)].append((open_, settle))

    rows: list[BucketMetrics] = []
    for label, bucket_pairs in sorted(buckets.items()):
        settles = [settle for _open, settle in bucket_pairs]
        metrics = _metrics_from_events([open_ for open_, _settle in bucket_pairs], settles)
        rows.append(
            BucketMetrics(
                label=label,
                trades=metrics.total_trades,
                wins=metrics.wins,
                losses=metrics.losses,
                pnl=metrics.total_pnl,
                win_rate=metrics.win_rate,
                profit_factor=metrics.profit_factor,
            )
        )
    return rows


def _skip_summary(skips: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "total": len(skips),
        "by_reason": _counter(Counter(str(event.get("reason", "unknown")) for event in skips)),
        "by_direction": _counter(Counter(str(event.get("direction", "unknown")) for event in skips)),
        "by_price_issue": _counter(
            Counter(str(event.get("price_issue", "none")) for event in skips if event.get("price_issue"))
        ),
        "by_shadow_status": _counter(
            Counter(str(event.get("shadow_status", "none")) for event in skips if event.get("shadow_status"))
        ),
    }


def _price_failure_summary(failures: Sequence[dict[str, Any]]) -> dict[str, Any]:
    issues = Counter()
    phases = Counter()
    directions = Counter()
    for event in failures:
        data = event.get("data", {})
        if not isinstance(data, dict):
            continue
        issues[str(data.get("price_issue", "unknown"))] += 1
        phases[str(data.get("market_phase", "unknown"))] += 1
        directions[str(data.get("direction", "unknown"))] += 1
    return {
        "total": len(failures),
        "by_issue": _counter(issues),
        "by_phase": _counter(phases),
        "by_direction": _counter(directions),
    }


def _settlement_summary(technical: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "delayed": sum(1 for event in technical if event.get("event") == "settlement_delayed"),
        "shadow_delayed": sum(
            1 for event in technical if event.get("event") == "shadow_settlement_delayed"
        ),
    }


def _strike_summary(technical: Sequence[dict[str, Any]]) -> dict[str, Any]:
    skipped_reasons = Counter()
    initialized = 0
    for event in technical:
        data = event.get("data", {})
        if event.get("event") == "strike_initialized":
            initialized += 1
        elif event.get("event") == "strike_init_skipped" and isinstance(data, dict):
            skipped_reasons[str(data.get("reason", "unknown"))] += 1
    return {
        "initialized": initialized,
        "skipped": sum(skipped_reasons.values()),
        "skipped_by_reason": _counter(skipped_reasons),
    }


def _feed_health_summary(run_log_path: Path | None) -> dict[str, Any]:
    if run_log_path is None or not run_log_path.exists():
        return {
            "stale_warning_count": 0,
            "recovery_count": 0,
            "max_latency_ms": Decimal("0"),
            "max_stale_for_s": Decimal("0"),
        }

    stale_warning_count = 0
    recovery_count = 0
    max_latency_ms = Decimal("0")
    max_stale_for_s = Decimal("0")
    latency_pattern = re.compile(r"max_latency=([0-9.]+)ms|Latency is ([0-9.]+)ms")
    stale_for_pattern = re.compile(r"stale_for=([0-9.]+)s")

    for line in run_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "CRITICAL STALENESS" in line:
            stale_warning_count += 1
        if "DATA FEED RECOVERED" in line:
            recovery_count += 1

        for match in latency_pattern.finditer(line):
            value = match.group(1) or match.group(2)
            max_latency_ms = max(max_latency_ms, _decimal(value))
        stale_for_match = stale_for_pattern.search(line)
        if stale_for_match:
            max_stale_for_s = max(max_stale_for_s, _decimal(stale_for_match.group(1)))

    return {
        "stale_warning_count": stale_warning_count,
        "recovery_count": recovery_count,
        "max_latency_ms": max_latency_ms,
        "max_stale_for_s": max_stale_for_s,
    }


def _price_bucket(value: object) -> str:
    price = _decimal(value)
    if price < Decimal("0.25"):
        return "<0.25"
    if price < Decimal("0.50"):
        return "0.25-0.49"
    if price < Decimal("0.75"):
        return "0.50-0.74"
    return ">=0.75"


def _edge_bucket(value: object) -> str:
    edge = _decimal(value)
    if edge < Decimal("0.05"):
        return "<0.05"
    if edge < Decimal("0.10"):
        return "0.05-0.10"
    if edge < Decimal("0.20"):
        return "0.10-0.20"
    return ">=0.20"


def _time_left_bucket(value: object) -> str:
    time_left = _decimal(value)
    if time_left < Decimal("60"):
        return "<60s"
    if time_left < Decimal("180"):
        return "60-179s"
    return "180s+"


def _counter(counter: Counter[str]) -> list[dict[str, Any]]:
    return [
        {"label": label, "count": count}
        for label, count in counter.most_common()
    ]


def _counter_lines(rows: Sequence[dict[str, Any]]) -> list[str]:
    if not rows:
        return ["- None"]
    return [f"- {row.get('label', 'unknown')}: {row.get('count', 0)}" for row in rows]


def _bucket_table(title: str, rows: Sequence[dict[str, Any]]) -> list[str]:
    lines = [
        f"### {title}",
        "",
        "| Bucket | Trades | Record | Win % | PnL | Profit factor |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    if not rows:
        lines.append("| None | 0 | 0W/0L | 0.00 | +0.00 | n/a |")
        return lines

    for row in rows:
        profit_factor = row.get("profit_factor")
        pf_text = "n/a" if profit_factor is None else _fmt_decimal(profit_factor)
        lines.append(
            f"| {row.get('label', 'unknown')} "
            f"| {row.get('trades', 0)} "
            f"| {row.get('wins', 0)}W/{row.get('losses', 0)}L "
            f"| {_fmt_decimal(row.get('win_rate'))} "
            f"| {_fmt_signed(row.get('pnl'))} "
            f"| {pf_text} |"
        )
    return lines


def _ratio_pct(numerator: int, denominator: int) -> Decimal:
    if denominator == 0:
        return Decimal("0")
    return Decimal(str(numerator)) / Decimal(str(denominator)) * Decimal("100")


def _average(values: Sequence[Decimal]) -> Decimal:
    if not values:
        return Decimal("0")
    return sum(values, Decimal("0")) / Decimal(str(len(values)))


def _decimal(value: object) -> Decimal:
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def _json_ready(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    if isinstance(value, tuple):
        return [_json_ready(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if hasattr(value, "__dataclass_fields__"):
        return _json_ready(asdict(value))
    return value


def _metrics_line(metrics: dict[str, Any]) -> str:
    profit_factor = metrics.get("profit_factor")
    pf_text = "n/a" if profit_factor is None else _fmt_decimal(profit_factor)
    return (
        f"- Settled: {metrics.get('total_trades', 0)} | "
        f"Pending: {metrics.get('pending', 0)} | "
        f"Record: {metrics.get('wins', 0)}W/{metrics.get('losses', 0)}L | "
        f"Win rate: {_fmt_decimal(metrics.get('win_rate'))}% | "
        f"PnL: ${_fmt_signed(metrics.get('total_pnl'))} | "
        f"Profit factor: {pf_text}"
    )


def _fmt_seconds(value: object) -> str:
    seconds = int(_decimal(value))
    if seconds <= 0:
        return "unknown"
    hours, remainder = divmod(seconds, 3600)
    minutes, _ = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _fmt_decimal(value: object) -> str:
    return f"{_decimal(value):.2f}"


def _fmt_signed(value: object) -> str:
    return f"{_decimal(value):+.2f}"
