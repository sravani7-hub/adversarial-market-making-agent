"""Tests for quote engine and adverse selection guard."""

import pytest
from decimal import Decimal

from src.config import MarketMakingConfig, AdverseSelectionConfig, FairValueConfig
from src.market_data.types import MarketState, Quote, Position, Side, Level
from src.pricing.fair_value import FairValueEstimator
from src.strategy.quote_engine import QuoteEngine, AdverseSelectionGuard, GuardAction, GuardDecision


@pytest.fixture
def mm_config():
    return MarketMakingConfig(
        base_spread_bps=5,
        max_spread_multiplier=10.0,
        target_position=1000,
        max_position=5000,
        min_quote_size=10,
        max_quote_size=1000,
        quote_refresh_ms=100,
        max_quote_age_ms=1000,
        kappa=Decimal("0.5"),
    )


@pytest.fixture
def as_config():
    return AdverseSelectionConfig(
        vpin_threshold=Decimal("0.7"),
        vpin_widen_multiplier=2.0,
        asymmetry_window=20,
        asymmetry_threshold=Decimal("0.6"),
        max_toxic_fills=5,
        toxic_cooldown_ms=5000,
    )


@pytest.fixture
def fv_config():
    return FairValueConfig(
        ewma_alpha=0.1,
        ewma_spread_alpha=0.15,
        ofi_window=100,
        vpin_window=50,
        kappa=Decimal("0.5"),
        alpha_inventory=Decimal("0.3"),
        beta_ofi=Decimal("0.2"),
        gamma_momentum=Decimal("0.1"),
    )


@pytest.fixture
def fair_value_estimator(fv_config):
    return FairValueEstimator(fv_config)


@pytest.fixture
def adverse_guard(as_config, fair_value_estimator):
    return AdverseSelectionGuard(as_config, fair_value_estimator)


@pytest.fixture
def quote_engine(mm_config, fair_value_estimator, adverse_guard):
    return QuoteEngine(mm_config, fair_value_estimator, adverse_guard)


@pytest.fixture
def market_state():
    return MarketState(
        symbol="TEST",
        mid_price=Decimal("100.00"),
        spread=Decimal("0.02"),
        bid_size=Decimal("1000"),
        ask_size=Decimal("1000"),
        volume_imbalance=Decimal("0"),
        volatility_ewma=Decimal("0.02"),
        vpin=Decimal("0"),
        last_trade_price=Decimal("100.00"),
        last_trade_side=Side.BUY,
        timestamp=1_000_000_000,
    )


@pytest.fixture
def position():
    return Position(symbol="TEST", quantity=Decimal("0"))


class TestQuoteEngine:
    """Tests for quote generation."""

    def test_generate_symmetric_quotes_flat_position(self, quote_engine, market_state, position):
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)

        # Should be symmetric around fair value
        assert bid.side == Side.BUY
        assert ask.side == Side.SELL
        assert bid.price < ask.price
        assert bid.size == ask.size == 1000  # max_quote_size

        # Spread should be at least base_spread
        mid = (bid.price + ask.price) / 2
        spread = ask.price - bid.price
        min_spread = market_state.mid_price * Decimal("5") / Decimal("10000")  # 5 bps
        assert spread >= min_spread

    def test_bid_ask_prices_around_fv(self, quote_engine, market_state, position):
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)

        fv = market_state.mid_price
        # Bid should be below FV, ask above
        assert bid.price < fv
        assert ask.price > fv

    def test_inventory_skew_long_position(self, quote_engine, market_state):
        long_position = Position(symbol="TEST", quantity=Decimal("2000"))
        bid, ask = quote_engine.generate_quotes(market_state, long_position.quantity, 1)

        # Long position -> skew down (lower bid, lower ask)
        flat_bid, flat_ask = quote_engine.generate_quotes(market_state, Decimal("0"), 2)
        assert bid.price < flat_bid.price
        assert ask.price < flat_ask.price

        # Bid size reduced, ask size increased
        assert bid.size < ask.size

    def test_inventory_skew_short_position(self, quote_engine, market_state):
        short_position = Position(symbol="TEST", quantity=Decimal("-2000"))
        bid, ask = quote_engine.generate_quotes(market_state, short_position.quantity, 1)

        # Short position -> skew up (higher bid, higher ask)
        flat_bid, flat_ask = quote_engine.generate_quotes(market_state, Decimal("0"), 2)
        assert bid.price > flat_bid.price
        assert ask.price > flat_ask.price

        # Bid size increased, ask size reduced
        assert bid.size > ask.size

    def test_spread_widening(self, quote_engine, market_state, position):
        # Apply spread multiplier
        quote_engine.spread_multiplier = 2.0
        bid_wide, ask_wide = quote_engine.generate_quotes(market_state, position.quantity, 1)

        # Reset
        quote_engine.spread_multiplier = 1.0
        bid_normal, ask_normal = quote_engine.generate_quotes(market_state, position.quantity, 2)

        spread_wide = ask_wide.price - bid_wide.price
        spread_normal = ask_normal.price - bid_normal.price

        # Wide spread should be ~2x normal
        assert spread_wide > spread_normal * Decimal("1.5")

    def test_quote_skewing_bid_pull(self, quote_engine, market_state, position):
        quote_engine.bid_pull_bps = 5
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)

        quote_engine.bid_pull_bps = 0
        bid_normal, ask_normal = quote_engine.generate_quotes(market_state, position.quantity, 2)

        # Bid should be pulled down (lower price)
        assert bid.price < bid_normal.price
        assert ask.price == ask_normal.price

    def test_quote_skewing_ask_pull(self, quote_engine, market_state, position):
        quote_engine.ask_pull_bps = 5
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)

        quote_engine.ask_pull_bps = 0
        bid_normal, ask_normal = quote_engine.generate_quotes(market_state, position.quantity, 2)

        # Ask should be pushed up (higher price)
        assert ask.price > ask_normal.price
        assert bid.price == bid_normal.price

    def test_bid_ask_crossing_prevention(self, quote_engine, market_state, position):
        # Extreme spread multiplier
        quote_engine.spread_multiplier = 100.0
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)

        # Even with extreme params, bid < ask should hold
        assert bid.price < ask.price

    def test_tick_rounding(self, quote_engine, market_state, position):
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)

        # Prices should be multiples of tick size (0.01)
        assert (bid.price * 100) == (bid.price * 100).to_integral_value()
        assert (ask.price * 100) == (ask.price * 100).to_integral_value()


class TestAdverseSelectionGuard:
    """Tests for adverse selection detection."""

    def test_normal_operation(self, adverse_guard, fair_value_estimator, market_state):
        # First update fair value estimator
        fair_value_estimator.update(
            MarketState(
                symbol="TEST", mid_price=Decimal("100"), spread=Decimal("0.02"),
                bid_size=Decimal("1000"), ask_size=Decimal("1000"),
                volume_imbalance=Decimal("0"), volatility_ewma=Decimal("0.02"),
                vpin=Decimal("0"), last_trade_price=Decimal("100"),
                last_trade_side=Side.BUY, timestamp=1_000_000_000
            ),
            []
        )

        decision = adverse_guard.on_fill(Side.BUY, Decimal("100.00"), market_state)
        assert decision.action == GuardAction.NORMAL

    def test_vpin_widening(self, adverse_guard, fair_value_estimator, market_state):
        # Manually set high VPIN
        # We need to feed enough volume to trigger VPIN
        for _ in range(60):
            fair_value_estimator.vpin_calculator.update(Side.BUY, Decimal("100"))

        market_state.vpin = fair_value_estimator.get_vpin()
        assert market_state.vpin > Decimal("0.7")

        decision = adverse_guard.on_fill(Side.BUY, Decimal("100.00"), market_state)
        assert decision.action == GuardAction.WIDEN_SPREADS
        assert decision.spread_multiplier == 2.0

    def test_asymmetry_skew_buy(self, adverse_guard, fair_value_estimator, market_state):
        # Record adverse buy fills
        for _ in range(15):
            fair_value_estimator.on_fill(Side.BUY, Decimal("100.05"), Decimal("100.00"))

        asymmetry = fair_value_estimator.get_asymmetry()
        assert asymmetry > Decimal("0.6")

        decision = adverse_guard.on_fill(Side.BUY, Decimal("100.05"), market_state)
        assert decision.action == GuardAction.SKEW_QUOTES
        assert decision.bid_pull_bps == 5

    def test_asymmetry_skew_sell(self, adverse_guard, fair_value_estimator, market_state):
        # Record adverse sell fills
        for _ in range(15):
            fair_value_estimator.on_fill(Side.SELL, Decimal("99.95"), Decimal("100.00"))

        asymmetry = fair_value_estimator.get_asymmetry()
        assert asymmetry > Decimal("0.6")

        decision = adverse_guard.on_fill(Side.SELL, Decimal("99.95"), market_state)
        assert decision.action == GuardAction.SKEW_QUOTES
        assert decision.ask_pull_bps == 5

    def test_toxic_fill_cooldown(self, adverse_guard, fair_value_estimator, market_state):
        # Trigger multiple toxic events
        adverse_guard.toxic_fill_count = 5  # At max

        decision = adverse_guard.on_fill(Side.BUY, Decimal("100.00"), market_state)
        assert decision.action == GuardAction.PULL_ALL_QUOTES
        assert decision.cooldown_ms == 5000
        assert adverse_guard.in_cooldown

    def test_cooldown_decay(self, adverse_guard):
        adverse_guard.in_cooldown = True
        adverse_guard.cooldown_remaining_ms = 1000

        adverse_guard.update_cooldown(500)
        assert adverse_guard.cooldown_remaining_ms == 500
        assert adverse_guard.in_cooldown

        adverse_guard.update_cooldown(500)
        assert adverse_guard.cooldown_remaining_ms == 0
        assert not adverse_guard.in_cooldown

    def test_guard_decision_application(self, quote_engine):
        # Test WIDEN_SPREADS
        decision = GuardDecision(GuardAction.WIDEN_SPREADS, spread_multiplier=3.0)
        quote_engine.apply_guard_decision(decision)
        assert quote_engine.spread_multiplier == 3.0

        # Test SKEW_QUOTES
        decision = GuardDecision(GuardAction.SKEW_QUOTES, bid_pull_bps=3, ask_pull_bps=0)
        quote_engine.apply_guard_decision(decision)
        assert quote_engine.bid_pull_bps == 3
        assert quote_engine.ask_pull_bps == 0

        # Test PULL_ALL_QUOTES
        decision = GuardDecision(GuardAction.PULL_ALL_QUOTES)
        quote_engine.apply_guard_decision(decision)
        assert quote_engine.spread_multiplier == 100.0

        # Test NORMAL
        decision = GuardDecision(GuardAction.NORMAL)
        quote_engine.apply_guard_decision(decision)
        assert quote_engine.spread_multiplier == 1.0
        assert quote_engine.bid_pull_bps == 0
        assert quote_engine.ask_pull_bps == 0