import pytest

from src.pricing import (
    FeeOptimizer,
    fair_value_yes,
    fair_value_no,
    edge,
    T_5MIN,
    polymarket_fee,
    net_edge,
    taker_adjusted_edge,
)


class TestPolymarketFee:
    def test_fee_at_50c(self):
        """Default crypto fee at 50c: 0.07 * 0.5 * 0.5 = 0.0175."""
        assert float(polymarket_fee(0.50)) == pytest.approx(0.0175)

    def test_fee_at_extremes(self):
        """Fee approaches zero at extremes."""
        assert float(polymarket_fee(0.01)) < 0.001
        assert float(polymarket_fee(0.99)) < 0.001

    def test_fee_symmetric(self):
        """Fee curve should be symmetric around 0.5."""
        assert float(polymarket_fee(0.3)) == pytest.approx(float(polymarket_fee(0.7)))

    def test_fee_exponent(self):
        """Market fee exponent comes from CLOB market info."""
        assert float(polymarket_fee(0.50, fee_rate=0.07, fee_exponent=2)) == pytest.approx(0.004375)


class TestNetEdge:
    def test_net_edge_profitable(self):
        """10% gross edge minus 1.75% fee at 50c should be positive (~8.25%)."""
        # gross = 0.60 - 0.50 = 0.10
        # fee(0.50) = 0.0175
        # net = 0.10 - 0.0175 = 0.0825
        assert net_edge(0.60, 0.50) == pytest.approx(0.0825)

    def test_net_edge_unprofitable(self):
        """1% gross edge minus 1.75% fee at 50c should be negative."""
        # gross = 0.52 - 0.50 = 0.02
        # fee(0.50) = 0.0175
        assert net_edge(0.51, 0.50) < 0


class TestTakerAdjustedEdge:
    def test_positive_directional_edge(self):
        """Buy edge is positive only when fair value clears price, fee, and buffer."""
        assert float(taker_adjusted_edge(0.60, 0.50, min_edge=0.05)) == pytest.approx(
            0.0325
        )

    def test_overpriced_token_is_not_tradeable(self):
        """A strong model disagreement in the other direction must not pass the gate."""
        assert float(taker_adjusted_edge(0.40, 0.50, min_edge=0.05)) == pytest.approx(
            -0.1675
        )


class TestFairValueYes:
    def test_atm_near_half(self):
        """At-the-money (S==K) with moderate vol should be near 0.5."""
        fv = fair_value_yes(S=100_000, K=100_000, sigma=0.80)
        assert 0.45 < fv < 0.55

    def test_deep_itm(self):
        """Spot well above strike should be near 1.0."""
        fv = fair_value_yes(S=110_000, K=100_000, sigma=0.80)
        assert fv > 0.95

    def test_deep_otm(self):
        """Spot well below strike should be near 0.0."""
        fv = fair_value_yes(S=90_000, K=100_000, sigma=0.80)
        assert fv < 0.05

    def test_higher_vol_widens(self):
        """Higher vol should push ATM value closer to 0.5 from both sides."""
        fv_low = fair_value_yes(S=101_000, K=100_000, sigma=0.30)
        fv_high = fair_value_yes(S=101_000, K=100_000, sigma=1.50)
        # Higher vol makes outcome less certain → closer to 0.5
        assert abs(fv_high - 0.5) < abs(fv_low - 0.5)

    def test_zero_vol_above_strike(self):
        """Zero vol with S > K should return 1.0 (deterministic)."""
        assert fair_value_yes(S=100_001, K=100_000, sigma=0.0) == 1.0

    def test_zero_vol_below_strike(self):
        """Zero vol with S < K should return 0.0."""
        assert fair_value_yes(S=99_999, K=100_000, sigma=0.0) == 0.0

    def test_expired(self):
        """T=0 should settle based on current price."""
        assert fair_value_yes(S=100_001, K=100_000, sigma=0.80, T=0.0) == 1.0
        assert fair_value_yes(S=99_999, K=100_000, sigma=0.80, T=0.0) == 0.0

    def test_invalid_inputs(self):
        with pytest.raises(ValueError):
            fair_value_yes(S=0, K=100_000, sigma=0.80)
        with pytest.raises(ValueError):
            fair_value_yes(S=100_000, K=-1, sigma=0.80)

    def test_result_bounded(self):
        """Fair value should always be in [0, 1]."""
        for S in [50_000, 100_000, 150_000]:
            for sigma in [0.1, 0.5, 1.0, 2.0]:
                fv = fair_value_yes(S=S, K=100_000, sigma=sigma)
                assert 0.0 <= fv <= 1.0

    def test_t_5min_default(self):
        """Default T should be 5/525600."""
        assert T_5MIN == pytest.approx(5.0 / 525600.0)


class TestFairValueNo:
    def test_complement(self):
        """Yes + No should equal 1.0."""
        yes = fair_value_yes(S=100_000, K=100_000, sigma=0.80)
        no = fair_value_no(S=100_000, K=100_000, sigma=0.80)
        assert yes + no == pytest.approx(1.0)


class TestEdge:
    def test_positive_edge(self):
        """Model thinks Yes is more likely than market."""
        assert edge(model_prob=0.60, market_prob=0.50) == pytest.approx(0.10)

    def test_negative_edge(self):
        """Model thinks Yes is less likely than market."""
        assert edge(model_prob=0.40, market_prob=0.55) == pytest.approx(-0.15)

    def test_no_edge(self):
        assert edge(model_prob=0.50, market_prob=0.50) == pytest.approx(0.0)

    def test_edge_threshold(self):
        """5% edge requirement from spec.md."""
        e = edge(model_prob=0.60, market_prob=0.50)
        assert abs(e) > 0.05  # Tradeable
        e2 = edge(model_prob=0.52, market_prob=0.50)
        assert abs(e2) < 0.05  # Not tradeable


class TestFeeOptimizer:
    def test_required_edge_at_50c(self):
        """At 50c: required = fee(0.50) + base_min_edge = 0.0175 + 0.05."""
        opt = FeeOptimizer(base_min_edge=0.05)
        req = float(opt.required_edge(0.50))
        assert req == pytest.approx(0.0175 + 0.05)

    def test_required_edge_longshot(self):
        """Longshot (<15%): adj_min = 0.075 (1.5×); fee is lower at extremes."""
        opt = FeeOptimizer(base_min_edge=0.05)
        req = float(opt.required_edge(0.10))
        assert req == pytest.approx(float(polymarket_fee(0.10)) + 0.075)

    def test_is_tradeable_sufficient_edge(self):
        """10% gross edge at 50c is tradeable."""
        opt = FeeOptimizer(base_min_edge=0.05)
        assert opt.is_tradeable(0.60, 0.50) is True

    def test_is_tradeable_insufficient_edge(self):
        """2% gross edge at 50c is not tradeable."""
        opt = FeeOptimizer(base_min_edge=0.05)
        assert opt.is_tradeable(0.52, 0.50) is False

    def test_is_tradeable_no_edge(self):
        """Zero edge is never tradeable."""
        opt = FeeOptimizer(base_min_edge=0.05)
        assert opt.is_tradeable(0.50, 0.50) is False

    def test_custom_min_edge(self):
        """Looser base_min_edge raises required_edge proportionally."""
        opt_tight = FeeOptimizer(base_min_edge=0.01)
        opt_loose = FeeOptimizer(base_min_edge=0.10)
        assert float(opt_loose.required_edge(0.50)) > float(opt_tight.required_edge(0.50))
