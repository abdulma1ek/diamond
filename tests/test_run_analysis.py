import json

from src import run_analysis
from src.run_analysis import render_markdown, summarize_run


def _write_jsonl(path, rows):
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")


def test_summarize_run_reports_paper_shadow_and_diagnostics(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    runs = logs / "runs"
    runs.mkdir()

    manifest = {
        "run_id": "paper_test",
        "git_commit": "abc123456789",
        "duration_s": 14400,
    }
    (runs / "paper_test_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (logs / "state.json").write_text(
        json.dumps({"engine_status": "STOPPED", "equity": 10.2, "roi_pct": 2.0}),
        encoding="utf-8",
    )
    _write_jsonl(
        logs / "trades.jsonl",
        [
            {
                "event": "open",
                "direction": "NO",
                "entry_price": 0.50,
                "edge": 0.22,
                "time_left": 240,
            },
            {"event": "settle", "correct": True, "pnl": 0.10},
            {
                "event": "open",
                "direction": "NO",
                "entry_price": 0.60,
                "edge": 0.12,
                "time_left": 90,
            },
            {"event": "settle", "correct": False, "pnl": -0.10},
            {
                "event": "shadow_open",
                "lane": "YES_QUARANTINE",
                "entry_price": 0.40,
                "edge": 0.21,
            },
        ],
    )
    _write_jsonl(
        logs / "thinking.jsonl",
        [
            {
                "phase": "decision",
                "action": "SKIP",
                "reason": "Price 0.84 outside 0.25-0.75 calibration band",
                "direction": "NO",
            },
            {
                "phase": "decision",
                "action": "SKIP",
                "reason": "Polymarket prices unavailable (active)",
                "direction": "NO",
                "price_issue": "rest_no_missing_ask",
            },
        ],
    )
    _write_jsonl(
        logs / "technical.jsonl",
        [
            {"event": "session_start", "data": {"run_id": "paper_test"}},
            {"event": "strike_initialized", "data": {"strike": 80000}},
            {
                "event": "price_lookup",
                "data": {
                    "status": "failed",
                    "price_issue": "rest_no_missing_ask",
                    "market_phase": "active",
                    "direction": "NO",
                },
            },
            {"event": "settlement_delayed", "data": {"reason": "btc_close_tick_stale"}},
        ],
    )
    run_log = runs / "paper_test.log"
    run_log.write_text(
        "CRITICAL STALENESS: Latency is 700.50ms > 500.00ms | stale_for=0.0s max_latency=700.50ms\n"
        "DATA FEED RECOVERED: stale_for=1.5s max_latency=700.50ms\n",
        encoding="utf-8",
    )

    summary = summarize_run(logs, run_log_path=run_log)

    assert summary["paper"]["total_trades"] == 2
    assert summary["paper"]["wins"] == 1
    assert summary["paper"]["losses"] == 1
    assert summary["shadow_yes"]["pending"] == 1
    assert summary["price_failures"]["by_issue"][0] == {
        "label": "rest_no_missing_ask",
        "count": 1,
    }
    assert summary["settlement"]["delayed"] == 1
    assert summary["strike_initialization"]["initialized"] == 1
    assert summary["feed_health"]["stale_warning_count"] == 1
    assert summary["feed_health"]["max_stale_for_s"] == 1.5


def test_render_markdown_includes_core_sections(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "state.json").write_text("{}", encoding="utf-8")
    _write_jsonl(logs / "trades.jsonl", [])
    _write_jsonl(logs / "thinking.jsonl", [])
    _write_jsonl(logs / "technical.jsonl", [])

    report = render_markdown(summarize_run(logs))

    assert "# Paper Run Summary" in report
    assert "## Paper" in report
    assert "## YES Shadow" in report
    assert "## Paper Breakdowns" in report
    assert "## Settlement And Strike" in report


def test_main_can_write_report_output(tmp_path, capsys):
    logs = tmp_path / "logs"
    logs.mkdir()
    output = tmp_path / "report.md"
    (logs / "state.json").write_text("{}", encoding="utf-8")
    _write_jsonl(logs / "trades.jsonl", [])
    _write_jsonl(logs / "thinking.jsonl", [])
    _write_jsonl(logs / "technical.jsonl", [])

    result = run_analysis.main(["--logs-dir", str(logs), "--output", str(output)])

    assert result == 0
    assert output.read_text(encoding="utf-8").startswith("# Paper Run Summary")
    assert capsys.readouterr().out.startswith("# Paper Run Summary")
