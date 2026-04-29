"""Binary Option (Cash-or-Nothing) pricing for 5-minute BTC markets.

Implements high-precision Black-Scholes for binary options with
Polymarket-specific fee adjustments.
"""

from decimal import Decimal
from math import log, exp, sqrt
from scipy.stats import norm


def polymarket_fee(price: float, base_fee: float = 0.0315) -> float:
    """Polymarket dynamic taker fee for 5-min crypto markets."""
    return base_fee * 4.0 * price * (1.0 - price)


def fair_value_binary_yes(
    S: float,
    K: float,
    sigma: float,
    T: float,
    r: float = 0.0,
    fee_rate: float | None = None,  # Now defaults to None for dynamic fee
) -> Decimal:
    """
    Calculate Fair Value for a Binary 'YES' token.

    Formula: e^(-rT) * N(d2)
    Where N(d2) is the probability BTC > K at expiration.
    """
    if T <= 0 or sigma <= 0:
        return Decimal("1.0") if S > K else Decimal("0.0")

    d2 = (log(S / K) + (r - 0.5 * sigma**2) * T) / (sigma * sqrt(T))
    prob_yes = norm.cdf(d2)

    # Adjust for Taker Fee (Edge must cover the fee to be neutral)
    # If we buy YES, we pay price + fee. FV is the intrinsic probability.
    # To compare with market price, we effectively reduce FV by the friction.
    fee = polymarket_fee(prob_yes) if fee_rate is None else fee_rate
    fv_adjusted = prob_yes - (prob_yes * fee)

    return Decimal(str(max(0.0001, min(0.9999, fv_adjusted))))


def net_edge(model_prob: float, market_price: float) -> float:
    """Edge after Polymarket dynamic fee."""
    gross_edge = model_prob - market_price
    fee = polymarket_fee(market_price)
    return gross_edge - fee


# 5 minutes in years (used as default T)
T_5MIN: float = 5.0 / 525600.0


def fair_value_yes(S: float, K: float, sigma: float, T: float = T_5MIN) -> float:
    """Fair value for YES token (no fee adjustment — raw probability)."""
    if S <= 0 or K <= 0:
        raise ValueError(f"S and K must be positive, got S={S}, K={K}")
    return float(fair_value_binary_yes(S, K, sigma, T, fee_rate=0.0))


def fair_value_no(S: float, K: float, sigma: float, T: float = T_5MIN) -> float:
    """Fair value for NO token (complement of YES)."""
    return 1.0 - fair_value_yes(S, K, sigma, T)


def edge(model_prob: float, market_prob: float) -> float:
    """Edge = model probability minus market probability."""
    return model_prob - market_prob


def calculate_volatility_z_score(current_vol: float, vol_history: list[float]) -> float:
    """Calculate Z-Score of current 1s volatility against history."""
    if len(vol_history) < 30:
        return 0.0

    import numpy as np

    mu = np.mean(vol_history)
    std = np.std(vol_history)

    if std == 0:
        return 0.0
    return (current_vol - mu) / std
