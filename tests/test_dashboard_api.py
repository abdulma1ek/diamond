import json
from decimal import Decimal

from src import dashboard_api


def test_compute_performance_breakdowns_groups_fee_adjusted_edges(tmp_path, monkeypatch):
    trades_log = tmp_path / "trades.jsonl"
    events = [
        {
            "event": "open",
            "direction": "NO",
            "entry_price": 0.45,
            "edge": 0.16,
            "time_left": 240,
        },
        {"event": "settle", "correct": True, "pnl": 0.12},
        {
            "event": "open",
            "direction": "YES",
            "entry_price": 0.70,
            "edge": 0.03,
            "time_left": 40,
        },
        {"event": "settle", "correct": False, "pnl": -0.10},
    ]
    trades_log.write_text("\n".join(json.dumps(event) for event in events))
    monkeypatch.setattr(dashboard_api, "TRADES_LOG", trades_log)

    breakdowns = dashboard_api.compute_performance_breakdowns()

    side_rows = {row.label: row for row in breakdowns.by_side}
    assert side_rows["NO"].trades == 1
    assert side_rows["NO"].wins == 1
    assert side_rows["NO"].pnl == Decimal("0.12")
    assert side_rows["YES"].losses == 1

    price_rows = {row.label: row for row in breakdowns.by_price}
    assert price_rows["0.25-0.49"].pnl == Decimal("0.12")
    assert price_rows["0.50-0.74"].pnl == Decimal("-0.10")

    edge_rows = {row.label: row for row in breakdowns.by_edge}
    assert edge_rows["0.10-0.20"].wins == 1
    assert edge_rows["<0.05"].losses == 1
