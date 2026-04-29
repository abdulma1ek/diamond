"""Binary Option (Cash-or-Nothing) pricing for 5-minute BTC markets.

Implements high-precision Black-Scholes for binary options with
Polymarket-specific fee adjustments.
"""

from decimal import Decimal
from math import log, exp, sqrt
from scipy.stats import norm
from nautilus_trader.model.objects import Price, Quantity


def polymarket_fee(price: Price | Decimal | float, base_fee: float = 0.0156) -> Price:
    """
    Polymarket dynamic taker fee for 5-min crypto markets.
    Reflects ~1.56% at 0.50 probability as per Feb 2026 update.
    Formula: base_fee * 4 * p * (1-p)
    """
    p = float(price)
    fee_val = base_fee * 4.0 * p * (1.0 - p)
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
    prob_yes = norm.cdf(d2)
    return max(0.0001, min(0.9999, prob_yes))


def taker_adjusted_edge(
    fv: Price | Decimal | float,
    market_price: Price | Decimal | float,
    min_edge: float = 0.05,
) -> Decimal:
    """
    Calculate the Taker-Adjusted Edge.
    Formula: |FV - MarketPrice| - (Fee + MinEdge)
    Returns Decimal for high-precision comparison.
    """
    fv_val = float(fv)
    mkt_val = float(market_price)
    fee = float(polymarket_fee(market_price))
    
    gross_edge = abs(fv_val - mkt_val)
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
