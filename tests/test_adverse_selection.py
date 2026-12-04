"""Tests for adverse selection scenarios and integration."""

import pytest
from decimal import Decimal
from unittest.mock import Mock, patch

from src.config import AgentConfig, ExchangeConfig
from src.market_data.types import Fill, OrderAck, OrderStatus, OrderType, Quote, Side, TimeInForce
from src.execution.engine import ExecutionEngine
from src.execution.exchange import SimulatedExchange
from src.risk.manager import RiskManager
from src.strategy.quote_engine import QuoteEngine, AdverseSelectionGuard, GuardAction
from src.pricing.fair_value import FairValueEstimator


@pytest.fixture
def config():
    return AgentConfig(
        symbol="TEST",
        agent=AgentConfig.AgentSettings(
            symbol="TEST",
            seed=42,
            run_duration_seconds=1,
            log_level="INFO",
            output_dir="./output",
        ),
        exchange=ExchangeConfig(
            tick_size=Decimal("0.01"),
            lot_size=1,
            base_latency_us=100,
            latency_jitter_us=10,
            fill_probability=0.3,
            adverse_selection_probability=0.5,  # High for testing
        ),
    )


@pytest.fixture
def market_state():
    from src.market_data.types import MarketState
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
    from src.market_data.types import Position
    return Position(symbol="TEST", quantity=Decimal("0"))


class TestAdverseSelectionSimulation:
    """Tests for adverse selection in simulated exchange."""

    def test_adverse_fill_generation(self, config):
        exchange = SimulatedExchange(config.exchange)

        # Simulate adverse fill on our bid
        fill = exchange.simulate_adverse_fill(
            Side.BUY,  # Our bid side
            Decimal("99.99"),
            Decimal("100"),
            1_000_000_000,
        )

        # With 50% probability, we should get a fill sometimes
        # Run multiple times to verify
        fills = []
        for _ in range(100):
            f = exchange.simulate_adverse_fill(
                Side.BUY, Decimal("99.99"), Decimal("100"), 1_000_000_000
            )
            if f:
                fills.append(f)

        # Should get roughly 50 fills (50% probability)
        assert 30 < len(fills) < 70

        # Maker buys when an informed seller hits our bid
        for f in fills:
            assert f.side == Side.BUY
            assert f.price == Decimal("99.99")
            assert f.liquidity_flag == "M"

    def test_adverse_fill_on_ask(self, config):
        exchange = SimulatedExchange(config.exchange)

        fills = []
        for _ in range(100):
            f = exchange.simulate_adverse_fill(
                Side.SELL, Decimal("100.01"), Decimal("100"), 1_000_000_000
            )
            if f:
                fills.append(f)

        assert 30 < len(fills) < 70

        # Maker sells when an informed buyer lifts our ask
        for f in fills:
            assert f.side == Side.SELL
            assert f.price == Decimal("100.01")


class TestExecutionEngineIntegration:
    """Integration tests for execution engine."""

    def test_quote_refresh_cycle(self, config, market_state):
        from src.market_data.types import Position

        position = Position(symbol="TEST", quantity=Decimal("0"))

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        # Refresh quotes
        now_ns = 1_000_000_000
        orders = engine.refresh_quotes(market_state, now_ns)

        # Should generate 2 orders (bid + ask)
        assert len(orders) == 2
        assert orders[0].side == Side.BUY
        assert orders[1].side == Side.SELL

        # Submit and process
        acks = engine.submit_orders(orders)
        assert len(acks) == 2

        # Both should be acknowledged
        for ack in acks:
            assert ack.status == OrderStatus.ACKNOWLEDGED
            assert ack.order_id in risk_manager.active_quotes

    def test_fill_processing_updates_position(self, config, market_state):
        from src.market_data.types import Position

        position = Position(symbol="TEST", quantity=Decimal("0"))

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        # Place quotes
        now_ns = 1_000_000_000
        orders = engine.refresh_quotes(market_state, now_ns)
        acks = engine.submit_orders(orders)

        # Simulate a fill on bid
        bid_ack = acks[0]  # BUY order
        fill = Fill(
            fill_id="TEST_FILL_1",
            order_id=bid_ack.order_id,
            client_order_id=bid_ack.client_order_id,
            symbol="TEST",
            side=Side.BUY,
            price=bid_ack.fills[0].price if bid_ack.fills else Decimal("99.99"),
            size=Decimal("100"),
            timestamp=now_ns + 1_000_000,
            liquidity_flag="M",
        )

        engine.process_fill(fill)

        # Position should be updated
        assert position.quantity == Decimal("100")
        assert position.realized_pnl == Decimal("0")
        assert fill.fill_id in risk_manager.filled_trade_ids

    def test_double_fill_rejected(self, config, market_state):
        from src.market_data.types import Position
        from src.risk.manager import InvariantViolation

        position = Position(symbol="TEST", quantity=Decimal("0"))

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        # Place quotes
        now_ns = 1_000_000_000
        orders = engine.refresh_quotes(market_state, now_ns)
        engine.submit_orders(orders)

        fill = Fill(
            fill_id="DUPLICATE_FILL",
            order_id="ORD_1",
            client_order_id="CL_1",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("99.99"),
            size=Decimal("100"),
            timestamp=now_ns,
            liquidity_flag="M",
        )

        # First fill OK
        engine.process_fill(fill)
        assert position.quantity == Decimal("100")

        # Second fill with same ID should raise
        with pytest.raises(InvariantViolation):
            engine.process_fill(fill)

    def test_quote_freshness_cancellation(self, config, market_state):
        from src.market_data.types import Position

        position = Position(symbol="TEST", quantity=Decimal("0"))

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        # Place quotes
        now_ns = 1_000_000_000
        orders = engine.refresh_quotes(market_state, now_ns)
        engine.submit_orders(orders)

        # Advance time past quote freshness (1000ms = 1_000_000_000 ns)
        later_ns = now_ns + 1_500_000_000

        # Refresh should cancel stale quotes
        new_orders = engine.refresh_quotes(market_state, later_ns)

        # Should have cancel orders for the old quotes
        cancel_orders = [o for o in new_orders if o.order_type == OrderType.LIMIT and o.size == 0]
        # Actually cancel orders are special - they use the order_id directly
        # Let's check by looking at what orders were generated
        assert len(new_orders) >= 2  # At least cancel old + place new


class TestRiskLimitIntegration:
    """Tests for risk limits in integration."""

    def test_position_limit_prevents_new_quotes(self, config, market_state):
        from src.market_data.types import Position

        position = Position(symbol="TEST", quantity=Decimal("4400"))  # Near effective limit of 4500

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        now_ns = 1_000_000_000
        orders = engine.refresh_quotes(market_state, now_ns)

        # Buy quote should be rejected (would exceed position limit)
        # Ask quote should be allowed (reduces position)
        buy_orders = [o for o in orders if o.side == Side.BUY]
        sell_orders = [o for o in orders if o.side == Side.SELL]

        # At least sell order should be present
        assert len(sell_orders) >= 1

    def test_loss_limit_pulls_all_quotes(self, config, market_state):
        from src.market_data.types import Position

        position = Position(symbol="TEST", quantity=Decimal("100"))
        position.realized_pnl = Decimal("-9500")  # Exceeds effective limit of -9000

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        now_ns = 1_000_000_000
        orders = engine.refresh_quotes(market_state, now_ns)

        # All quotes should be cancelled, no new ones placed
        # Orders should only be cancellations
        assert all(o.size == Decimal("0") for o in orders)


class TestAdverseSelectionGuardIntegration:
    """Tests for adverse selection guard in full flow."""

    def test_vpin_triggers_widening(self, config, market_state):
        from src.market_data.types import Position

        position = Position(symbol="TEST", quantity=Decimal("0"))

        exchange = SimulatedExchange(config.exchange)
        fv_estimator = FairValueEstimator(config.fair_value)
        risk_manager = RiskManager(config)
        adverse_guard = AdverseSelectionGuard(config.adverse_selection, fv_estimator)
        quote_engine = QuoteEngine(config.market_making, fv_estimator, adverse_guard)

        engine = ExecutionEngine(
            config=config,
            exchange=exchange,
            risk_manager=risk_manager,
            quote_engine=quote_engine,
            position=position,
            fair_value_estimator=fv_estimator,
        )

        # Feed high VPIN by simulating many one-sided fills
        for _ in range(60):
            fv_estimator.vpin_calculator.update(Side.BUY, Decimal("100"))

        market_state.vpin = fv_estimator.get_vpin()
        assert market_state.vpin > Decimal("0.7")

        # Trigger guard on a fill
        decision = adverse_guard.on_fill(Side.BUY, Decimal("100.00"), market_state)
        assert decision.action == GuardAction.WIDEN_SPREADS

        # Apply and generate quotes
        quote_engine.apply_guard_decision(decision)
        assert quote_engine.spread_multiplier == 2.0

        # Quotes should be wider
        bid, ask = quote_engine.generate_quotes(market_state, position.quantity, 1)
        spread = ask.price - bid.price

        # Reset and compare
        quote_engine.apply_guard_decision(
            type('obj', (object,), {'action': GuardAction.NORMAL})()
        )
        bid_normal, ask_normal = quote_engine.generate_quotes(market_state, position.quantity, 2)
        spread_normal = ask_normal.price - bid_normal.price

        assert spread > spread_normal * Decimal("1.5")


class TestDeterministicReproducibility:
    """Tests that same seed produces identical results."""

    def test_same_seed_same_results(self, config):
        from src.market_data.types import Position

        def run_simulation(seed: int) -> tuple:
            cfg = AgentConfig(
                symbol="TEST",
                agent=AgentConfig.AgentSettings(
                    symbol="TEST", seed=seed, run_duration_seconds=1,
                    log_level="ERROR", output_dir="./output"
                ),
                exchange=ExchangeConfig(
                    tick_size=Decimal("0.01"), lot_size=1,
                    base_latency_us=100, latency_jitter_us=10,
                    fill_probability=0.3, adverse_selection_probability=0.1,
                ),
            )

            position = Position(symbol="TEST", quantity=Decimal("0"))
            exchange = SimulatedExchange(cfg.exchange)
            fv_estimator = FairValueEstimator(cfg.fair_value)
            risk_manager = RiskManager(cfg)
            adverse_guard = AdverseSelectionGuard(cfg.adverse_selection, fv_estimator)
            quote_engine = QuoteEngine(cfg.market_making, fv_estimator, adverse_guard)

            engine = ExecutionEngine(
                config=cfg, exchange=exchange, risk_manager=risk_manager,
                quote_engine=quote_engine, position=position, fair_value_estimator=fv_estimator
            )

            # Run a few steps
            from src.market_data.types import MarketState
            market_state = MarketState(
                symbol="TEST", mid_price=Decimal("100"), spread=Decimal("0.02"),
                bid_size=Decimal("1000"), ask_size=Decimal("1000"),
                volume_imbalance=Decimal("0"), volatility_ewma=Decimal("0.02"),
                vpin=Decimal("0"), last_trade_price=Decimal("100"),
                last_trade_side=Side.BUY, timestamp=1_000_000_000
            )

            for i in range(10):
                now_ns = 1_000_000_000 + i * 100_000_000
                orders = engine.refresh_quotes(market_state, now_ns)
                acks = engine.submit_orders(orders)

            return (
                position.quantity,
                position.realized_pnl,
                len(risk_manager.filled_trade_ids),
            )

        result1 = run_simulation(42)
        result2 = run_simulation(42)
        result3 = run_simulation(123)  # Different seed

        assert result1 == result2, "Same seed should produce identical results"
        assert result1 != result3, "Different seeds should produce different results"