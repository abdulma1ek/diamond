"""Balance-neutral shadow prediction ledger.

Used to measure quarantined strategy lanes without changing paper balance.
"""

import time
from dataclasses import dataclass
from decimal import Decimal


@dataclass
class ShadowPrediction:
    """A simulated prediction that records would-have performance only."""

    direction: str
    window_start: int
    btc_entry: Decimal
    market_yes: Decimal
    market_no: Decimal
    entry_price: Decimal
    num_tokens: Decimal
    stake: Decimal
    signal_score: float
    fair_value: Decimal
    edge: Decimal
    fee: Decimal
    timestamp: float
    settle_ts: float | None = None
    settlement_price: Decimal | None = None
    source: str = ""
    time_left_s: int = 0
    settled: bool = False
    correct: bool = False
    btc_exit: Decimal = Decimal("0")
    pnl: Decimal = Decimal("0")


class ShadowLedger:
    """Track would-have trades without touching the paper account."""

    def __init__(self, stake: Decimal = Decimal("0.10")) -> None:
        self.stake = stake
        self.predictions: list[ShadowPrediction] = []
        self.pending: list[ShadowPrediction] = []
        self.wins = 0
        self.losses = 0
        self.total_pnl = Decimal("0")
        self._open_keys: set[tuple[str, int]] = set()

    def can_record(self, direction: str, window_start: int) -> bool:
        """Return whether this lane can record a shadow trade in the window."""
        return (direction, window_start) not in self._open_keys

    def record_prediction(
        self,
        direction: str,
        window_start: int,
        btc_spot: Decimal,
        market_yes: Decimal,
        market_no: Decimal,
        signal_score: float,
        fair_value: Decimal,
        edge: Decimal,
        fee: Decimal,
        settle_ts: float | None = None,
        settlement_price: Decimal | None = None,
        source: str = "",
        time_left_s: int = 0,
    ) -> ShadowPrediction | None:
        """Record one would-have prediction for a market window."""
        if not self.can_record(direction, window_start):
            return None

        entry_price = market_yes if direction == "YES" else market_no
        if entry_price <= 0 or entry_price >= Decimal("1.0"):
            return None

        pred = ShadowPrediction(
            direction=direction,
            window_start=window_start,
            btc_entry=btc_spot,
            market_yes=market_yes,
            market_no=market_no,
            entry_price=entry_price,
            num_tokens=self.stake / entry_price,
            stake=self.stake,
            signal_score=signal_score,
            fair_value=fair_value,
            edge=edge,
            fee=fee,
            timestamp=time.time(),
            settle_ts=settle_ts,
            settlement_price=settlement_price,
            source=source,
            time_left_s=time_left_s,
        )
        self.pending.append(pred)
        self.predictions.append(pred)
        self._open_keys.add((direction, window_start))
        return pred

    def due_predictions(self, now: float | None = None) -> list[ShadowPrediction]:
        """Return pending shadow predictions whose settlement time arrived."""
        now = time.time() if now is None else now
        return [pred for pred in self.pending if self._should_settle(pred, now)]

    def settle_prediction(
        self,
        pred: ShadowPrediction,
        current_btc: Decimal,
    ) -> ShadowPrediction | None:
        """Settle a pending shadow prediction."""
        if pred not in self.pending or pred.settled:
            return None

        pred.btc_exit = current_btc
        pred.settled = True

        settlement_price = pred.settlement_price or pred.btc_entry
        btc_went_up = current_btc > settlement_price
        pred.correct = btc_went_up if pred.direction == "YES" else not btc_went_up

        if pred.correct:
            pred.pnl = (Decimal("1.0") - pred.entry_price) * pred.num_tokens
            self.wins += 1
        else:
            pred.pnl = -pred.stake
            self.losses += 1

        self.total_pnl += pred.pnl
        self.pending.remove(pred)
        return pred

    def _should_settle(self, pred: ShadowPrediction, now: float) -> bool:
        elapsed = now - pred.timestamp
        return now >= pred.settle_ts if pred.settle_ts is not None else elapsed >= 300
