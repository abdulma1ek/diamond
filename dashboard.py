"""Minimal live dashboard for Diamond paper trading decisions."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any

import plotly.graph_objects as go
import streamlit as st

from src.dashboard_api import (
    compute_performance,
    compute_performance_breakdowns,
    get_decisions,
    get_latest_evaluations,
    get_model_state,
    get_open_trades,
    get_settlements,
    is_bot_running,
)
from src.polymarket_feed import current_window_ts


st.set_page_config(
    page_title="Diamond Core",
    page_icon="DI",
    layout="wide",
    initial_sidebar_state="collapsed",
)


CSS = """
<style>
:root {
    --bg: #020509;
    --panel: rgba(6, 18, 24, 0.9);
    --panel-soft: rgba(9, 25, 32, 0.76);
    --line: rgba(185, 245, 255, 0.2);
    --line-strong: rgba(210, 250, 255, 0.55);
    --text: #f3feff;
    --muted: #83a9b0;
    --ice: #e8fbff;
    --cyan: #87f7ff;
    --blue: #43a7ff;
    --green: #86f5b2;
    --amber: #ffd66b;
    --red: #ff6d8d;
    --card-radius: 6px;
}

.stApp {
    background:
        linear-gradient(135deg, rgba(4, 13, 20, 0.96), rgba(2, 5, 9, 1)),
        linear-gradient(90deg, transparent 0, rgba(185, 245, 255, 0.04) 50%, transparent 100%),
        repeating-linear-gradient(
            0deg,
            rgba(185, 245, 255, 0.032) 0,
            rgba(185, 245, 255, 0.032) 1px,
            transparent 1px,
            transparent 36px
        );
    color: var(--text);
    font-family: Inter, system-ui, sans-serif;
}

.block-container {
    padding: 0.85rem 1.8rem 1.4rem;
    max-width: 1600px;
}

#MainMenu,
footer,
header,
[data-testid="stHeader"],
[data-testid="stToolbar"],
[data-testid="stDecoration"],
[data-testid="stStatusWidget"],
[data-testid="stAppToolbar"],
.stDeployButton,
.stAppToolbar {
    display: none !important;
    visibility: hidden !important;
    height: 0 !important;
    min-height: 0 !important;
    max-height: 0 !important;
}

[data-testid="stSidebar"] {
    background: #03090d;
    border-right: 1px solid var(--line);
}

h1, h2, h3, p {
    letter-spacing: 0;
}

.topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    border: 1px solid var(--line);
    background: rgba(6, 13, 13, 0.82);
    padding: 0.8rem 1rem;
    margin-bottom: 1rem;
    border-radius: var(--card-radius);
}

.brand {
    display: flex;
    align-items: baseline;
    gap: 0.8rem;
}

.brand-title {
    font-size: clamp(1.35rem, 2.3vw, 2.1rem);
    font-weight: 800;
    line-height: 1;
    color: var(--ice);
    text-shadow: 0 0 16px rgba(135, 247, 255, 0.2);
}

.brand-sub {
    color: var(--muted);
    font-size: 0.75rem;
    font-weight: 700;
    text-transform: uppercase;
}

.status {
    border: 1px solid var(--line-strong);
    color: var(--cyan);
    padding: 0.35rem 0.6rem;
    font-size: 0.72rem;
    font-weight: 800;
    text-transform: uppercase;
    text-align: center;
    white-space: nowrap;
}

.status.offline {
    color: var(--amber);
    border-color: rgba(244, 193, 93, 0.38);
}

.metric-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 0.75rem;
    margin-bottom: 1rem;
}

.metric {
    border: 1px solid var(--line);
    background: var(--panel-soft);
    padding: 0.75rem;
    min-height: 84px;
    border-radius: var(--card-radius);
}

.metric-label {
    color: var(--muted);
    font-size: 0.68rem;
    font-weight: 800;
    text-transform: uppercase;
}

.metric-value {
    font-size: clamp(1.1rem, 1.8vw, 1.55rem);
    font-weight: 800;
    margin-top: 0.25rem;
    white-space: nowrap;
}

.metric-foot {
    color: var(--muted);
    font-size: 0.75rem;
    margin-top: 0.2rem;
}

.section-title {
    color: var(--muted);
    font-size: 0.72rem;
    font-weight: 900;
    text-transform: uppercase;
    margin: 0.1rem 0 0.55rem;
}

.core-wrap {
    border: 1px solid var(--line);
    background:
        linear-gradient(135deg, rgba(11, 37, 49, 0.9), rgba(3, 8, 13, 0.9)),
        repeating-linear-gradient(
            45deg,
            rgba(232, 251, 255, 0.035) 0,
            rgba(232, 251, 255, 0.035) 1px,
            transparent 1px,
            transparent 42px
        );
    min-height: 450px;
    padding: 1rem;
    display: grid;
    place-items: center;
    position: relative;
    overflow: hidden;
    border-radius: var(--card-radius);
}

.core-wrap::before,
.core-wrap::after {
    content: "";
    position: absolute;
    inset: 1.1rem;
    border: 1px solid rgba(94, 234, 212, 0.12);
    pointer-events: none;
}

.core-wrap::after {
    inset: 2.2rem;
    border-color: rgba(67, 167, 255, 0.14);
    transform: skew(-4deg);
}

.core-node {
    width: min(420px, 85%);
    aspect-ratio: 1;
    clip-path: polygon(50% 0, 94% 31%, 77% 100%, 23% 100%, 6% 31%);
    border: 1px solid var(--line-strong);
    background:
        linear-gradient(120deg, transparent 0 24%, rgba(232, 251, 255, 0.11) 24% 25%, transparent 25% 50%, rgba(135, 247, 255, 0.1) 50% 51%, transparent 51%),
        linear-gradient(60deg, rgba(135, 247, 255, 0.1), rgba(67, 167, 255, 0.05)),
        rgba(3, 9, 13, 0.97);
    display: grid;
    place-items: center;
    text-align: center;
    padding: 1.2rem;
    box-shadow: inset 0 0 110px rgba(135, 247, 255, 0.08);
    z-index: 1;
}

.core-kicker {
    color: var(--muted);
    font-size: 0.72rem;
    font-weight: 900;
    text-transform: uppercase;
}

.core-direction {
    color: var(--ice);
    font-size: clamp(2.2rem, 5.5vw, 5rem);
    font-weight: 900;
    line-height: 0.95;
    margin: 0.55rem 0 0.2rem;
    text-shadow: 0 0 22px rgba(135, 247, 255, 0.24);
}

.core-score {
    color: var(--text);
    font-size: clamp(1rem, 1.9vw, 1.5rem);
    font-weight: 800;
}

.core-subgrid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0.55rem;
    width: 100%;
    margin-top: 1rem;
}

.core-stat {
    border-top: 1px solid var(--line);
    padding-top: 0.55rem;
}

.core-stat span {
    display: block;
    color: var(--muted);
    font-size: 0.65rem;
    font-weight: 800;
    text-transform: uppercase;
}

.core-stat strong {
    display: block;
    font-size: 0.92rem;
    margin-top: 0.15rem;
}

.panel {
    border: 1px solid var(--line);
    background: var(--panel);
    padding: 0.85rem;
    margin-bottom: 0.8rem;
    border-radius: var(--card-radius);
}

.panel.highlight {
    border-color: var(--line-strong);
    background:
        linear-gradient(135deg, rgba(185, 245, 255, 0.08), rgba(67, 167, 255, 0.03)),
        var(--panel);
}

.feed-grid,
.factor-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.55rem;
}

.feed-cell,
.factor {
    border: 1px solid rgba(185, 245, 255, 0.14);
    background: rgba(2, 7, 11, 0.62);
    padding: 0.62rem;
    min-height: 70px;
    border-radius: var(--card-radius);
}

.feed-cell.wide {
    grid-column: 1 / -1;
}

.feed-cell span,
.factor span {
    color: var(--muted);
    display: block;
    font-size: 0.64rem;
    font-weight: 900;
    text-transform: uppercase;
}

.feed-cell strong,
.factor strong {
    color: var(--ice);
    display: block;
    font-size: 1rem;
    margin-top: 0.16rem;
}

.feed-cell small,
.factor small {
    color: var(--muted);
    display: block;
    font-size: 0.72rem;
    margin-top: 0.15rem;
}

.why-text {
    color: var(--text);
    font-size: 0.88rem;
    line-height: 1.48;
}

.why-title {
    color: var(--ice);
    font-size: 1.15rem;
    font-weight: 900;
    margin-bottom: 0.35rem;
}

.decision {
    border-left: 2px solid var(--line-strong);
    background: rgba(8, 18, 18, 0.8);
    padding: 0.78rem;
    margin-bottom: 0.62rem;
    border-radius: 0 var(--card-radius) var(--card-radius) 0;
}

.decision.trade {
    border-left-color: var(--green);
}

.decision.skip {
    border-left-color: var(--amber);
}

.decision.cooldown {
    border-left-color: var(--muted);
}

.decision-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 0.8rem;
}

.decision-head .status {
    min-width: 96px;
}

.decision-title {
    font-size: 0.95rem;
    font-weight: 900;
}

.decision-time {
    color: var(--muted);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.72rem;
    white-space: nowrap;
}

.decision-reason {
    color: var(--text);
    font-size: 0.78rem;
    margin-top: 0.35rem;
}

.decision-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0.45rem;
    margin-top: 0.55rem;
}

.kv {
    border-top: 1px solid rgba(94, 234, 212, 0.12);
    padding-top: 0.35rem;
}

.kv span {
    display: block;
    color: var(--muted);
    font-size: 0.61rem;
    font-weight: 800;
    text-transform: uppercase;
}

.kv strong {
    display: block;
    color: var(--text);
    font-size: 0.78rem;
    margin-top: 0.1rem;
    overflow-wrap: anywhere;
}

.terminal {
    background: rgba(2, 5, 5, 0.94);
    border: 1px solid rgba(94, 234, 212, 0.16);
    color: var(--cyan);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.72rem;
    line-height: 1.65;
    padding: 0.85rem;
    min-height: 265px;
    max-height: 380px;
    overflow: hidden;
    white-space: pre-wrap;
    border-radius: var(--card-radius);
}

.bars {
    display: flex;
    align-items: flex-end;
    gap: 3px;
    height: 78px;
    border: 1px solid rgba(94, 234, 212, 0.16);
    background: rgba(2, 5, 5, 0.76);
    padding: 0.5rem;
}

.bar {
    flex: 1;
    min-width: 3px;
    background: var(--muted);
    opacity: 0.85;
}

.bar.pass.yes {
    background: var(--green);
}

.bar.pass.no {
    background: var(--red);
}

.bar.flat {
    background: var(--cyan);
    opacity: 0.35;
}

.trade-row {
    display: grid;
    grid-template-columns: auto 1fr auto;
    gap: 0.55rem;
    align-items: center;
    border-top: 1px solid rgba(94, 234, 212, 0.12);
    padding: 0.55rem 0;
    font-size: 0.78rem;
}

.trade-side {
    color: var(--cyan);
    font-weight: 900;
}

.trade-meta {
    color: var(--muted);
    overflow-wrap: anywhere;
}

.breakdown-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.76rem;
}

.breakdown-table th,
.breakdown-table td {
    border-top: 1px solid rgba(94, 234, 212, 0.12);
    padding: 0.42rem 0.35rem;
    text-align: right;
}

.breakdown-table th:first-child,
.breakdown-table td:first-child {
    text-align: left;
}

.breakdown-table th {
    color: var(--muted);
    font-weight: 800;
}

.empty {
    color: var(--muted);
    border: 1px solid rgba(94, 234, 212, 0.13);
    background: rgba(2, 5, 5, 0.55);
    padding: 0.85rem;
    font-size: 0.82rem;
    border-radius: var(--card-radius);
}

.window-caption {
    color: var(--muted);
    font-size: 0.76rem;
    line-height: 1.4;
    margin-top: -0.15rem;
}

.live-dot {
    display: inline-block;
    width: 7px;
    height: 7px;
    border-radius: 99px;
    background: var(--green);
    box-shadow: 0 0 10px rgba(134, 245, 178, 0.75);
    margin-right: 0.42rem;
}

.live-dot.stale {
    background: var(--amber);
    box-shadow: 0 0 10px rgba(255, 214, 107, 0.55);
}

[data-testid="stPlotlyChart"] {
    border: 1px solid var(--line);
    background: rgba(2, 8, 12, 0.84);
    border-radius: var(--card-radius);
    padding: 0.35rem;
    margin-bottom: 0.8rem;
}

.ok {
    color: var(--green);
}

.warn {
    color: var(--amber);
}

.bad {
    color: var(--red);
}

@media (max-width: 1100px) {
    .metric-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }

    .core-wrap {
        min-height: 440px;
    }
}

@media (max-width: 640px) {
    .block-container {
        padding: 0.8rem;
    }

    .topbar {
        align-items: flex-start;
        flex-direction: column;
    }

    .metric-grid,
    .feed-grid,
    .factor-grid,
    .decision-grid {
        grid-template-columns: 1fr;
    }

    .core-node {
        width: 92%;
    }
}
</style>
"""


def main() -> None:
    st.markdown(CSS, unsafe_allow_html=True)

    with st.sidebar:
        live_updates = st.toggle("Live updates", value=True)
        refresh_seconds = st.slider("Cadence", 0.5, 5.0, 1.0, 0.5)
        decision_limit = st.slider("Decision depth", 10, 80, 35)

    run_every = f"{refresh_seconds}s" if live_updates else None

    @st.fragment(run_every=run_every)
    def live_dashboard() -> None:
        render_dashboard(decision_limit)

    live_dashboard()


def render_dashboard(decision_limit: int) -> None:
    state = get_model_state()
    running = is_bot_running()
    decisions = list(reversed(get_decisions(limit=decision_limit)))
    evaluations = get_latest_evaluations(limit=420)
    latest_eval = evaluations[-1] if evaluations else {}
    open_trades = list(reversed(get_open_trades()))[:8]
    settlements = list(reversed(get_settlements(limit=8)))
    performance = compute_performance()
    breakdowns = compute_performance_breakdowns()

    render_topbar(state, running)
    render_metrics(state, performance, running)

    left, center, right = st.columns([1.05, 1.42, 1.05], gap="medium")

    with left:
        render_current_decision(state, decisions[0] if decisions else {}, running)
        render_decisions(decisions[:7])

    with center:
        render_core(state, latest_eval, running)
        render_market_feed(state, latest_eval)
        render_signal_strip(evaluations)

    with right:
        render_polymarket_window(state, evaluations, decisions, running)
        render_signal_factors(state, latest_eval)
        render_terminal(decisions, settlements)
        render_performance_breakdowns(breakdowns)
        render_open_trades(open_trades, state, running)
        render_settlements(settlements)


def render_topbar(state: dict[str, Any], running: bool) -> None:
    status_class = "status" if running else "status offline"
    status_text = "online" if running else "waiting"
    now = datetime.now().strftime("%H:%M:%S")
    question = safe_text(state.get("market_question") or "No active market")

    st.markdown(
        f"""
        <div class="topbar">
            <div class="brand">
                <div class="brand-title">DIAMOND</div>
                <div class="brand-sub">{question}</div>
            </div>
            <div style="display:flex; gap:0.6rem; align-items:center;">
                <div class="{status_class}">{status_text}</div>
                <div class="status">{now}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_metrics(state: dict[str, Any], performance: Any, running: bool) -> None:
    btc = fmt_money(state.get("btc_price"), 2)
    strike = fmt_money(state.get("strike"), 2)
    equity = fmt_money(state.get("equity") or state.get("balance"), 2)
    cash = fmt_money(state.get("balance"), 2)
    roi = fmt_pct(state.get("roi_pct"), 2)
    pending = int((state.get("pending") if running else performance.pending) or 0)
    uptime = fmt_duration(state.get("uptime_s", 0))
    record = f"{state.get('wins', 0)}W / {state.get('losses', 0)}L / {pending}P"
    engine_status = safe_text((state.get("engine_status") if running else "stale") or "idle")
    skipped = int(state.get("trades_skipped") or 0)
    risk_status = safe_text(state.get("risk_status") or ("HALTED" if state.get("risk_halted") else "OK"))
    risk_reason = safe_text(state.get("risk_reason") or "")
    risk_copy = f"risk {risk_status.lower()}"
    if risk_reason:
        risk_copy = f"{risk_copy}: {risk_reason}"

    st.markdown(
        f"""
        <div class="metric-grid">
            <div class="metric">
                <div class="metric-label">Spot / Strike</div>
                <div class="metric-value">{btc}</div>
                <div class="metric-foot">K {strike}</div>
            </div>
            <div class="metric">
                <div class="metric-label">Equity / Cash</div>
                <div class="metric-value">{equity}</div>
                <div class="metric-foot">cash {cash} | ROI {roi}</div>
            </div>
            <div class="metric">
                <div class="metric-label">Record</div>
                <div class="metric-value">{record}</div>
                <div class="metric-foot">PnL {fmt_money(state.get("total_pnl"), 2)}</div>
            </div>
            <div class="metric">
                <div class="metric-label">Runtime</div>
                <div class="metric-value">{uptime}</div>
                <div class="metric-foot">{engine_status} | {risk_copy} | skipped {skipped}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_core(state: dict[str, Any], latest_eval: dict[str, Any], running: bool) -> None:
    direction = safe_text(state.get("signal_direction") or "FLAT")
    if not running and not state:
        direction = "IDLE"
    score = fmt_signed(state.get("signal_score"), 4)
    threshold = fmt_num(state.get("signal_threshold"), 4)
    source = safe_text(state.get("price_source") or "none")
    time_left = fmt_duration(state.get("time_left_s", 0))
    fv_yes = fmt_prob(prefer_value(state.get("fair_value_yes"), latest_eval.get("fv_yes")))
    mkt_yes = fmt_price(prefer_positive(state.get("market_yes"), latest_eval.get("mkt_yes")))
    edge_yes = fmt_signed(prefer_value(state.get("edge_yes"), latest_eval.get("edge_yes")), 4)
    open_stake = fmt_money(state.get("open_stake"), 2)

    st.markdown(
        f"""
        <div class="core-wrap">
            <div class="core-node">
                <div>
                    <div class="core-kicker">Diamond Core</div>
                    <div class="core-direction">{direction}</div>
                    <div class="core-score">score {score} / {threshold}</div>
                    <div class="core-subgrid">
                        <div class="core-stat"><span>YES FV</span><strong>{fv_yes}</strong></div>
                        <div class="core-stat"><span>YES Ask</span><strong>{mkt_yes}</strong></div>
                        <div class="core-stat"><span>YES Edge</span><strong>{edge_yes}</strong></div>
                        <div class="core-stat"><span>Source</span><strong>{source}</strong></div>
                        <div class="core-stat"><span>Window</span><strong>{time_left}</strong></div>
                        <div class="core-stat"><span>Open Stake</span><strong>{open_stake}</strong></div>
                    </div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_signal_strip(evaluations: list[dict[str, Any]]) -> None:
    bars = []
    for item in evaluations[-52:]:
        score = abs(as_float(item.get("score")))
        height = max(8, min(76, int(score * 95) + 8))
        direction = str(item.get("direction") or "FLAT").lower()
        passes = "pass" if item.get("passes") else ""
        if direction not in {"yes", "no"}:
            direction = "flat"
        bars.append(f'<div class="bar {passes} {direction}" style="height:{height}px"></div>')

    if not bars:
        bars.append('<div class="empty">No signal evaluations yet.</div>')

    st.markdown(
        f"""
        <div class="panel" style="margin-top:0.8rem;">
            <div class="section-title">Signal Trace</div>
            <div class="bars">{''.join(bars)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_current_decision(
    state: dict[str, Any],
    latest_decision: dict[str, Any],
    running: bool,
) -> None:
    action, reason = current_decision_copy(state, latest_decision, running)
    direction = safe_text(state.get("signal_direction") or "FLAT")
    score = fmt_signed(state.get("signal_score"), 4)
    threshold = fmt_num(state.get("signal_threshold"), 4)
    risk_status = safe_text(state.get("risk_status") or ("HALTED" if state.get("risk_halted") else "OK"))
    risk_reason = safe_text(state.get("risk_reason") or "")
    risk_copy = risk_status if not risk_reason else f"{risk_status}: {risk_reason}"

    st.markdown(
        f"""
        <div class="panel highlight">
            <div class="section-title">Current Decision</div>
            <div class="why-title">{safe_text(action)}</div>
            <div class="why-text">{safe_text(reason)}</div>
            <div class="decision-grid" style="margin-top:0.7rem;">
                <div class="kv"><span>Dir</span><strong>{direction}</strong></div>
                <div class="kv"><span>Score</span><strong>{score}</strong></div>
                <div class="kv"><span>Gate</span><strong>{threshold}</strong></div>
                <div class="kv"><span>Risk</span><strong>{risk_copy}</strong></div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_market_feed(state: dict[str, Any], latest_eval: dict[str, Any]) -> None:
    yes = prefer_positive(state.get("market_yes"), latest_eval.get("mkt_yes"))
    no = prefer_positive(state.get("market_no"), latest_eval.get("mkt_no"))
    fv_yes = prefer_value(state.get("fair_value_yes"), latest_eval.get("fv_yes"))
    fv_no = prefer_value(state.get("fair_value_no"), latest_eval.get("fv_no"))
    btc = prefer_positive(state.get("btc_price"), latest_eval.get("price"))
    strike = prefer_positive(state.get("strike"), latest_eval.get("strike"))

    st.markdown(
        f"""
        <div class="panel highlight" style="margin-top:0.8rem;">
            <div class="section-title">Price Feed</div>
            <div class="feed-grid">
                <div class="feed-cell">
                    <span>BTC Spot</span>
                    <strong>{fmt_money(btc, 2)}</strong>
                    <small>strike {fmt_money(strike, 2)}</small>
                </div>
                <div class="feed-cell">
                    <span>Window</span>
                    <strong>{fmt_duration(state.get("time_left_s", 0))}</strong>
                    <small>{safe_text(state.get("price_source") or "no source")}</small>
                </div>
                <div class="feed-cell">
                    <span>YES Ask</span>
                    <strong>{fmt_price(yes)}</strong>
                    <small>FV {fmt_prob(fv_yes)} | edge {fmt_signed(state.get("edge_yes"), 4)}</small>
                </div>
                <div class="feed-cell">
                    <span>NO Ask</span>
                    <strong>{fmt_price(no)}</strong>
                    <small>FV {fmt_prob(fv_no)} | edge {fmt_signed(state.get("edge_no"), 4)}</small>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_polymarket_window(
    state: dict[str, Any],
    evaluations: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    running: bool,
) -> None:
    market_url = polymarket_url(state, running)
    safe_market_url = safe_text(market_url)
    window_start, window_end = market_window_bounds(state, running)
    window_evals = [
        item
        for item in evaluations
        if window_start <= as_float(item.get("ts")) <= window_end
    ]
    window_decisions = [
        item
        for item in decisions
        if window_start <= as_float(item.get("ts")) <= window_end
    ]
    live_class = "live-dot" if running else "live-dot stale"
    price_source = safe_text(state.get("price_source") or "no source")
    caption = (
        f"{fmt_time(window_start)}-{fmt_time(window_end)} local | "
        f"{len(window_evals)} ticks | {price_source}"
    )

    st.markdown(
        f"""
        <div class="panel">
            <div class="decision-head">
                <div>
                    <div class="section-title"><span class="{live_class}"></span>Current Window Market</div>
                    <div class="window-caption">{safe_text(caption)}</div>
                </div>
                <a class="status" href="{safe_market_url}" target="_blank" rel="noreferrer">Open Market</a>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    render_window_chart(state, window_evals, window_decisions, window_start, window_end)


def render_window_chart(
    state: dict[str, Any],
    evaluations: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    window_start: float,
    window_end: float,
) -> None:
    if not evaluations:
        st.markdown(
            '<div class="empty">Waiting for current-window Polymarket price ticks.</div>',
            unsafe_allow_html=True,
        )
        return

    fig = go.Figure()
    _add_line_trace(fig, evaluations, "mkt_yes", "YES ask", "#86f5b2")
    _add_line_trace(fig, evaluations, "fv_yes", "Model FV", "#87f7ff", dash="dot")
    _add_line_trace(fig, evaluations, "mkt_no", "NO ask", "#ff6d8d", dash="dash")
    _add_line_trace(fig, evaluations, "price", "BTC spot", "#ffd66b", yaxis="y2")

    strike = maybe_float(state.get("strike"))
    if strike is not None:
        xs = [datetime.fromtimestamp(window_start), datetime.fromtimestamp(window_end)]
        fig.add_trace(
            go.Scatter(
                x=xs,
                y=[strike, strike],
                mode="lines",
                name="Strike",
                line={"color": "rgba(255,255,255,0.38)", "width": 1, "dash": "dot"},
                yaxis="y2",
                hovertemplate="Strike %{y:,.2f}<extra></extra>",
            )
        )

    trade_x: list[datetime] = []
    trade_y: list[float] = []
    trade_text: list[str] = []
    skip_x: list[datetime] = []
    skip_y: list[float] = []
    skip_text: list[str] = []
    for decision in decisions:
        timestamp = as_float(decision.get("ts"))
        y_value = decision_yes_axis_value(decision)
        if y_value is None:
            continue
        action = str(decision.get("action") or "").upper()
        text = (
            f"{action} {safe_text(decision.get('direction') or '')}<br>"
            f"edge {fmt_signed(decision.get('edge'), 4)}<br>"
            f"{safe_text(decision.get('reason') or '')}"
        )
        if action == "TRADE":
            trade_x.append(datetime.fromtimestamp(timestamp))
            trade_y.append(y_value)
            trade_text.append(text)
        elif action == "SKIP":
            skip_x.append(datetime.fromtimestamp(timestamp))
            skip_y.append(y_value)
            skip_text.append(text)

    if skip_x:
        fig.add_trace(
            go.Scatter(
                x=skip_x,
                y=skip_y,
                mode="markers",
                name="Skipped gate",
                marker={"color": "rgba(255,214,107,0.65)", "size": 6, "symbol": "circle"},
                text=skip_text,
                hovertemplate="%{text}<extra></extra>",
            )
        )

    if trade_x:
        fig.add_trace(
            go.Scatter(
                x=trade_x,
                y=trade_y,
                mode="markers",
                name="Paper trade",
                marker={
                    "color": "#e8fbff",
                    "size": 11,
                    "symbol": "diamond",
                    "line": {"color": "#86f5b2", "width": 2},
                },
                text=trade_text,
                hovertemplate="%{text}<extra></extra>",
            )
        )

    fig.update_layout(
        height=330,
        margin={"l": 42, "r": 52, "t": 10, "b": 34},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(2,7,11,0.70)",
        font={"color": "#dffcff", "family": "Inter, system-ui, sans-serif", "size": 11},
        hovermode="x unified",
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "left",
            "x": 0,
            "font": {"size": 10},
        },
        xaxis={
            "range": [datetime.fromtimestamp(window_start), datetime.fromtimestamp(window_end)],
            "showgrid": True,
            "gridcolor": "rgba(185,245,255,0.08)",
            "zeroline": False,
        },
        yaxis={
            "title": "Polymarket",
            "range": [0, 1],
            "tickformat": ".0%",
            "showgrid": True,
            "gridcolor": "rgba(185,245,255,0.08)",
            "zeroline": False,
        },
        yaxis2={
            "title": "BTC",
            "overlaying": "y",
            "side": "right",
            "showgrid": False,
            "tickprefix": "$",
            "separatethousands": True,
            "zeroline": False,
        },
    )
    fig.update_xaxes(tickformat="%H:%M:%S")

    st.plotly_chart(
        fig,
        use_container_width=True,
        config={"displayModeBar": False, "responsive": True},
    )


def _add_line_trace(
    fig: go.Figure,
    evaluations: list[dict[str, Any]],
    field: str,
    name: str,
    color: str,
    *,
    dash: str | None = None,
    yaxis: str | None = None,
) -> None:
    xs: list[datetime] = []
    ys: list[float] = []
    for item in evaluations:
        value = maybe_float(item.get(field))
        timestamp = maybe_float(item.get("ts"))
        if value is None or timestamp is None:
            continue
        xs.append(datetime.fromtimestamp(timestamp))
        ys.append(value)

    if not xs:
        return

    trace: dict[str, Any] = {
        "x": xs,
        "y": ys,
        "mode": "lines",
        "name": name,
        "line": {"color": color, "width": 2, **({"dash": dash} if dash else {})},
        "hovertemplate": f"{name} %{{y:.4f}}<extra></extra>",
    }
    if yaxis:
        trace["yaxis"] = yaxis
    fig.add_trace(go.Scatter(**trace))


def render_signal_factors(state: dict[str, Any], latest_eval: dict[str, Any]) -> None:
    vol = state.get("realized_vol") or latest_eval.get("vol")
    vol_regime = state.get("vol_regime") or latest_eval.get("vol_regime") or "unknown"
    factors = [
        ("OBI", state.get("obi_ema") or latest_eval.get("obi_ema"), "order book imbalance"),
        ("CVD", state.get("cvd_ema") or latest_eval.get("cvd_ema"), "trade pressure"),
        (
            "Momentum",
            state.get("momentum_ema") or latest_eval.get("momentum_ema"),
            "micro price drift",
        ),
        (
            "Funding",
            state.get("funding_raw") or latest_eval.get("funding"),
            "perp bias",
        ),
        (
            "Large Trade",
            state.get("large_trade_bias") or latest_eval.get("large_trade_bias"),
            "block flow",
        ),
        ("Vol", vol, safe_text(vol_regime)),
    ]
    cells = []
    for label, value, foot in factors:
        cells.append(
            f'<div class="factor"><span>{safe_text(label)}</span>'
            f"<strong>{fmt_signed(value, 4)}</strong>"
            f"<small>{safe_text(foot)}</small></div>"
        )

    st.markdown(
        f"""
        <div class="panel">
            <div class="section-title">Live Inputs</div>
            <div class="factor-grid">{''.join(cells)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_decisions(decisions: list[dict[str, Any]]) -> None:
    cards = "".join(decision_card(item) for item in decisions)
    if not cards:
        cards = '<div class="empty">No decisions logged yet.</div>'

    st.markdown(
        f"""
        <div class="panel">
            <div class="section-title">Decision Feed</div>
            {cards}
        </div>
        """,
        unsafe_allow_html=True,
    )


def decision_card(decision: dict[str, Any]) -> str:
    action = safe_text(decision.get("action") or "OBSERVE")
    action_class = action.lower()
    direction = safe_text(decision.get("direction") or "")
    title = decision_title(decision)
    reason = safe_text(decision.get("reason") or "No reason recorded")
    ts = fmt_time(decision.get("ts"))

    return (
        f'<div class="decision {action_class}">'
        f'<div class="decision-head"><div class="decision-title">{title}</div>'
        f'<div class="decision-time">{ts}</div></div>'
        f'<div class="decision-reason">{reason}</div>'
        '<div class="decision-grid">'
        f'<div class="kv"><span>Dir</span><strong>{direction or "flat"}</strong></div>'
        f'<div class="kv"><span>Price</span><strong>{fmt_price(decision.get("target_price"))}</strong></div>'
        f'<div class="kv"><span>FV</span><strong>{fmt_prob(decision.get("fv"))}</strong></div>'
        f'<div class="kv"><span>Edge</span><strong>{fmt_signed(decision.get("edge"), 4)}</strong></div>'
        f'<div class="kv"><span>Score</span><strong>{fmt_signed(decision.get("score"), 4)}</strong></div>'
        f'<div class="kv"><span>Fee</span><strong>{fmt_price(decision.get("fee"))}</strong></div>'
        f'<div class="kv"><span>OBI</span><strong>{fmt_signed(decision.get("obi_ema"), 4)}</strong></div>'
        f'<div class="kv"><span>CVD</span><strong>{fmt_signed(decision.get("cvd_ema"), 4)}</strong></div>'
        f'<div class="kv"><span>Source</span><strong>{safe_text(decision.get("source") or decision.get("fee_source") or "")}</strong></div>'
        "</div></div>"
    )


def decision_title(decision: dict[str, Any]) -> str:
    action = str(decision.get("action") or "OBSERVE").upper()
    direction = str(decision.get("direction") or "").upper()
    price = fmt_price(decision.get("target_price"))
    if action == "TRADE":
        return safe_text(f"BUY {direction} @ {price}")
    if action == "SKIP" and direction:
        return safe_text(f"SKIP {direction} @ {price}")
    if action == "COOLDOWN":
        return "COOLDOWN"
    return safe_text(action)


def render_terminal(
    decisions: list[dict[str, Any]],
    settlements: list[dict[str, Any]],
) -> None:
    lines = []
    for item in decisions[:14]:
        lines.append(decision_line(item))
    for item in settlements[:4]:
        lines.append(settlement_line(item))
    if not lines:
        lines = ["awaiting decision stream"]

    st.markdown(
        f"""
        <div class="panel">
            <div class="section-title">Core Output</div>
            <div class="terminal">{safe_text(chr(10).join(lines))}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def decision_line(decision: dict[str, Any]) -> str:
    time_text = fmt_time(decision.get("ts"))
    action = str(decision.get("action") or "OBSERVE").upper()
    direction = str(decision.get("direction") or "").upper()
    price = fmt_price(decision.get("target_price"))
    edge = fmt_signed(decision.get("edge"), 4)
    reason = str(decision.get("reason") or "no reason")
    if direction:
        return f"{time_text} | {action:<8} | {direction:<3} {price} | edge {edge} | {reason}"
    return f"{time_text} | {action:<8} | {reason}"


def settlement_line(item: dict[str, Any]) -> str:
    time_text = fmt_time(item.get("ts"))
    result = "WIN" if item.get("correct") else "LOSS"
    direction = str(item.get("direction") or "").upper()
    pnl = fmt_money(item.get("pnl"), 2)
    move = fmt_signed(item.get("btc_move"), 2)
    return f"{time_text} | SETTLE   | {result} {direction} | pnl {pnl} | move {move}"


def render_performance_breakdowns(breakdowns: Any) -> None:
    sections = [
        ("Side", breakdowns.by_side),
        ("Price", breakdowns.by_price),
        ("Edge", breakdowns.by_edge),
        ("Clock", breakdowns.by_time_left),
    ]
    blocks = []
    for title, rows in sections:
        body = "".join(breakdown_row(row) for row in rows[:4])
        if not body:
            body = '<tr><td colspan="5" class="trade-meta">No settled trades.</td></tr>'
        blocks.append(
            f"""
            <div class="section-title">{safe_text(title)}</div>
            <table class="breakdown-table">
                <thead>
                    <tr><th>Bucket</th><th>N</th><th>WR</th><th>PnL</th><th>Edge</th></tr>
                </thead>
                <tbody>{body}</tbody>
            </table>
            """
        )

    st.markdown(
        f"""
        <div class="panel">
            <div class="section-title">Performance Breakdown</div>
            {''.join(blocks)}
        </div>
        """,
        unsafe_allow_html=True,
    )


def breakdown_row(row: Any) -> str:
    return (
        "<tr>"
        f"<td>{safe_text(row.label)}</td>"
        f"<td>{row.trades}</td>"
        f"<td>{fmt_pct(row.win_rate, 1)}</td>"
        f"<td>{fmt_money(row.pnl, 2)}</td>"
        f"<td>{fmt_signed(row.avg_edge, 3)}</td>"
        "</tr>"
    )


def render_open_trades(
    open_trades: list[dict[str, Any]],
    state: dict[str, Any],
    running: bool,
) -> None:
    rows = []
    for trade in open_trades:
        rows.append(
            f'<div class="trade-row"><div class="trade-side">'
            f'{safe_text(trade.get("direction") or "")}</div>'
            f'<div class="trade-meta">entry {fmt_price(trade.get("entry_price"))} '
            f'| BTC {fmt_money(trade.get("btc_entry"), 2)}</div>'
            f'<div>{fmt_money(trade.get("stake"), 2)}</div></div>'
        )

    if not rows:
        rows.append('<div class="empty">No open paper positions.</div>')

    pending_count = int((state.get("pending") if running else len(open_trades)) or 0)

    st.markdown(
        f"""
        <div class="panel">
            <div class="section-title">Open Positions</div>
            <div class="trade-row">
                <div class="trade-side">PENDING</div>
                <div class="trade-meta">{pending_count} active</div>
                <div>{fmt_money(state.get("open_stake"), 2)}</div>
            </div>
            {''.join(rows)}
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_settlements(settlements: list[dict[str, Any]]) -> None:
    rows = []
    for item in settlements[:5]:
        result_class = "ok" if item.get("correct") else "bad"
        result = "WIN" if item.get("correct") else "LOSS"
        rows.append(
            f'<div class="trade-row"><div class="trade-side {result_class}">{result}</div>'
            f'<div class="trade-meta">{safe_text(item.get("direction") or "")} '
            f'| move {fmt_signed(item.get("btc_move"), 2)}</div>'
            f'<div>{fmt_money(item.get("pnl"), 2)}</div></div>'
        )

    if not rows:
        rows.append('<div class="empty">No settlements yet.</div>')

    st.markdown(
        f"""
        <div class="panel">
            <div class="section-title">Settlements</div>
            {''.join(rows)}
        </div>
        """,
        unsafe_allow_html=True,
    )


def polymarket_url(state: dict[str, Any], running: bool) -> str:
    window_ts = polymarket_window_ts(state, running)
    return f"https://polymarket.com/event/btc-updown-5m-{window_ts}"


def polymarket_window_ts(state: dict[str, Any], running: bool) -> int:
    window_start = state.get("market_window_start") if running else None
    try:
        return int(window_start) if window_start else current_window_ts()
    except (TypeError, ValueError):
        return current_window_ts()


def market_window_bounds(state: dict[str, Any], running: bool) -> tuple[int, int]:
    start = polymarket_window_ts(state, running)
    end_value = state.get("market_window_end") if running else None
    try:
        end = int(end_value) if end_value else start + 300
    except (TypeError, ValueError):
        end = start + 300
    if end <= start:
        end = start + 300
    return start, end


def decision_yes_axis_value(decision: dict[str, Any]) -> float | None:
    market_yes = maybe_float(decision.get("market_yes"))
    if market_yes is not None:
        return market_yes

    target = maybe_float(decision.get("target_price"))
    if target is None:
        return None

    direction = str(decision.get("direction") or "").upper()
    if direction == "NO":
        return 1.0 - target
    return target


def current_decision_copy(
    state: dict[str, Any],
    latest_decision: dict[str, Any],
    running: bool,
) -> tuple[str, str]:
    if not running:
        return (
            "Waiting for live run",
            "The dashboard is wired, but the bot has not written a fresh state file in the last few seconds.",
        )

    action = str(latest_decision.get("action") or "").upper()
    if action == "TRADE":
        direction = str(latest_decision.get("direction") or "").upper()
        return f"BUY {direction}", str(latest_decision.get("reason") or "Trade opened")
    if action == "SKIP":
        direction = str(latest_decision.get("direction") or "").upper()
        return f"SKIP {direction}", str(latest_decision.get("reason") or "Gate blocked")

    risk_status = str(state.get("risk_status") or "").upper()
    risk_reason = str(state.get("risk_reason") or "")
    if risk_status in {"PAUSED", "HALTED"}:
        detail = f": {risk_reason}" if risk_reason else ""
        return f"RISK {risk_status}", f"Trading is blocked{detail}."

    direction = str(state.get("signal_direction") or "FLAT").upper()
    score = as_float(state.get("signal_score"))
    threshold = as_float(state.get("signal_threshold"))
    passes = bool(state.get("signal_passes"))
    if passes:
        return (
            f"Candidate {direction}",
            f"Signal score {score:+.4f} cleared threshold {threshold:.4f}; waiting on price, edge, fee, risk, and cooldown gates.",
        )

    return (
        "HOLD",
        f"No order because score {score:+.4f} has not cleared threshold {threshold:.4f}. Current lean is {direction}.",
    )


def safe_text(value: Any) -> str:
    return html.escape(str(value))


def maybe_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def prefer_value(primary: Any, fallback: Any) -> Any:
    return fallback if primary is None or primary == "" else primary


def prefer_positive(primary: Any, fallback: Any) -> Any:
    primary_number = maybe_float(primary)
    if primary_number is None or primary_number <= 0:
        return fallback
    return primary


def as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def fmt_num(value: Any, digits: int = 2) -> str:
    return f"{as_float(value):.{digits}f}"


def fmt_signed(value: Any, digits: int = 2) -> str:
    number = as_float(value)
    return f"{number:+.{digits}f}"


def fmt_money(value: Any, digits: int = 2) -> str:
    return f"${as_float(value):,.{digits}f}"


def fmt_price(value: Any) -> str:
    if value is None or value == "":
        return "--"
    return f"${as_float(value):.2f}"


def fmt_prob(value: Any) -> str:
    if value is None or value == "":
        return "--"
    return f"{as_float(value):.3f}"


def fmt_pct(value: Any, digits: int = 1) -> str:
    return f"{as_float(value):+.{digits}f}%"


def fmt_time(value: Any) -> str:
    timestamp = as_float(value)
    if timestamp <= 0:
        return "--:--:--"
    return datetime.fromtimestamp(timestamp).strftime("%H:%M:%S")


def fmt_duration(value: Any) -> str:
    seconds = max(0, int(as_float(value)))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes:02d}:{secs:02d}"


if __name__ == "__main__":
    main()
