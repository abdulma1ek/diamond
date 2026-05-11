"""Binary Option (Cash-or-Nothing) pricing for 5-minute BTC markets.

Implements high-precision Black-Scholes for binary options with
Polymarket-specific fee adjustments and calibration-aware edge calculation.

Calibration adjustments derived from:
  research/prediction_market_analysis/src/analysis/polymarket/polymarket_win_rate_by_price.py
"""

from decimal import Decimal
from math import log, sqrt
from scipy.stats import norm
from nautilus_trader.model.objects import Price

from src.market_calibration import CalibrationAdjuster, LongshotBiasFilter


DEFAULT_TAKER_FEE_RATE: Decimal = Decimal("0.07")
DEFAULT_FEE_EXPONENT: Decimal = Decimal("1")


def fee_rate_from_bps(fee_rate_bps: int) -> Decimal:
    """Convert a CLOB fee rate in basis points to its decimal rate."""
    return Decimal(str(fee_rate_bps)) / Decimal("10000")


def _decimal_power(base: Decimal, exponent: Decimal) -> Decimal:
    if exponent == exponent.to_integral_value():
        return base ** int(exponent)
    return Decimal(str(float(base) ** float(exponent)))


def polymarket_fee(
    price: Price | Decimal | float,
    fee_rate: Decimal | float = DEFAULT_TAKER_FEE_RATE,
    fee_exponent: Decimal | float = DEFAULT_FEE_EXPONENT,
) -> Price:
    """Polymarket CLOB fee per share in probability units.

    Current CLOB V2 market info exposes a category/market fee rate and an
    exponent. The client-side fee curve is:
        fee_per_share = fee_rate * (price * (1 - price)) ** fee_exponent

    `fee_rate` should come from market info (`fd.r`) or from
    `get_fee_rate_bps(token_id) / 10000`. The default is the crypto taker
    rate used only as an explicit fallback in tests/offline tools.
    """
    p = Decimal(str(float(price)))
    rate = Decimal(str(fee_rate))
    exponent = Decimal(str(fee_exponent))
    base = p * (Decimal("1") - p)
    fee_val = rate * _decimal_power(base, exponent)
    return Price.from_str(f"{fee_val:.8f}")


def fair_value_binary_yes(
    S: float,
    K: float,
    sigma: float,
    T: float,
    r: float = 0.0,
) -> float:
    """
    Calculate Fair Value (intrinsic probability) for a Binary 'YES' token.
    Internal calculation helper using floats for math functions.
    """
    if T <= 0 or sigma <= 0:
        return 1.0 if S > K else 0.0

    d2 = (log(S / K) + (r - 0.5 * sigma**2) * T) / (sigma * sqrt(T))
    prob_yes = float(norm.cdf(d2))
    return max(0.0001, min(0.9999, prob_yes))


def taker_adjusted_edge(
    fv: Price | Decimal | float,
    market_price: Price | Decimal | float,
    min_edge: float = 0.05,
    fee_rate: Decimal | float = DEFAULT_TAKER_FEE_RATE,
    fee_exponent: Decimal | float = DEFAULT_FEE_EXPONENT,
) -> Decimal:
    """
    Calculate directional taker-adjusted edge for buying a token.
    Formula: (FV - MarketPrice) - (Fee + MinEdge)
    Returns Decimal for high-precision comparison.
    """
    fv_val = float(fv)
    mkt_val = float(market_price)
    fee = float(
        polymarket_fee(
            market_price,
            fee_rate=fee_rate,
            fee_exponent=fee_exponent,
        )
    )
    
    gross_edge = fv_val - mkt_val
    adj_edge = gross_edge - (fee + min_edge)
    return Decimal(str(adj_edge))


# 5 minutes in years (used as default T)
T_5MIN: float = 5.0 / 525600.0


def fair_value_yes(S: Price | float, K: Price | float, sigma: float, T: float = T_5MIN) -> Price:
    """Fair value for YES token (raw probability). Returns Nautilus Price."""
    s_val = float(S)
    k_val = float(K)
    
    if s_val <= 0 or k_val <= 0:
        raise ValueError(f"S and K must be positive, got S={s_val}, K={k_val}")
    
    fv = fair_value_binary_yes(s_val, k_val, sigma, T)
    return Price.from_str(f"{fv:.8f}")


def fair_value_no(S: Price | float, K: Price | float, sigma: float, T: float = T_5MIN) -> Price:
    """Fair value for NO token (complement of YES). Returns Nautilus Price."""
    fv_yes = fair_value_yes(S, K, sigma, T)
    fv_no = 1.0 - float(fv_yes)
    return Price.from_str(f"{fv_no:.8f}")


def edge(model_prob: float | Price, market_prob: float | Price) -> float:
    """Edge = model probability minus market probability."""
    return float(model_prob) - float(market_prob)


def net_edge(
    fv: float,
    market_price: float,
    fee_rate: Decimal | float = DEFAULT_TAKER_FEE_RATE,
    fee_exponent: Decimal | float = DEFAULT_FEE_EXPONENT,
) -> float:
    """Gross edge minus the dynamic Polymarket taker fee (no min_edge deduction).

    Kept for backward compatibility with tests. For trade gating use taker_adjusted_edge.
    Formula: |fv - market_price| - fee(market_price)
    """
    gross = abs(fv - market_price)
    fee = float(
        polymarket_fee(
            market_price,
            fee_rate=fee_rate,
            fee_exponent=fee_exponent,
        )
    )
    return gross - fee


def calibration_adjusted_fair_value(
    raw_fv: Price | float,
    market_price: Price | float | Decimal,
    adjuster: CalibrationAdjuster | None = None,
) -> Price:
    """Return a calibration-corrected fair value for a YES token.

    Applies the empirical calibration bias from prediction-market-analysis
    (polymarket_win_rate_by_price) to shade the raw Black-Scholes estimate
    toward the empirically observed win-rate curve.

    At extreme prices (< 15% or > 85%), the longshot bias means the market
    systematically overprices outcomes; this correction reduces the fair value
    estimate to avoid overpaying for biased tokens.

    Args:
        raw_fv: Raw Black-Scholes fair value probability.
        market_price: Current market ask price for the YES token.
        adjuster: CalibrationAdjuster instance; a default is created if None.

    Returns:
        Calibration-adjusted fair value as a Nautilus Price object.
    """
    if adjuster is None:
        adjuster = CalibrationAdjuster()
    adjusted = adjuster.adjust(float(raw_fv), float(market_price))
    return Price.from_str(f"{adjusted:.8f}")


class FeeOptimizer:
    """Unified edge gate combining dynamic Polymarket fee and longshot bias.

    Replaces the separate taker_adjusted_edge + LongshotBiasFilter calls in
    SignalGenerationStrategy._price_and_log with a single is_tradeable() check.
    """

    def __init__(self, base_min_edge: float = 0.05) -> None:
        self.base_min_edge = base_min_edge
        self._longshot = LongshotBiasFilter()

    def required_edge(
        self,
        market_price: float | Decimal | Price,
        fee_rate: Decimal | float = DEFAULT_TAKER_FEE_RATE,
        fee_exponent: Decimal | float = DEFAULT_FEE_EXPONENT,
    ) -> Decimal:
        """Minimum gross edge to trade: fee(market_price) + longshot-adjusted min_edge."""
        mkt = float(market_price)
        fee = float(polymarket_fee(mkt, fee_rate=fee_rate, fee_exponent=fee_exponent))
        adj_min = self._longshot.adjusted_min_edge(self.base_min_edge, mkt)
        return Decimal(str(fee + adj_min))

    def is_tradeable(
        self,
        fv: float | Decimal | Price,
        market_price: float | Decimal | Price,
        fee_rate: Decimal | float = DEFAULT_TAKER_FEE_RATE,
        fee_exponent: Decimal | float = DEFAULT_FEE_EXPONENT,
    ) -> bool:
        """True if gross |fv - market_price| meets or exceeds required_edge."""
        gross = abs(float(fv) - float(market_price))
        return Decimal(str(gross)) >= self.required_edge(
            market_price,
            fee_rate=fee_rate,
            fee_exponent=fee_exponent,
        )


def calculate_volatility_z_score(current_vol: float, vol_history: list[float]) -> float:
    """Calculate Z-Score of current 1s volatility against history."""
    if len(vol_history) < 30:
        return 0.0

    import numpy as np

    mu = float(np.mean(vol_history))
    std = float(np.std(vol_history))

    if std == 0:
        return 0.0
    return float((current_vol - mu) / std)
