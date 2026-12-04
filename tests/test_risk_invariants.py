"""Tests for risk management and invariant enforcement."""

import pytest
from decimal import Decimal

from src.config import AgentConfig, MarketMakingConfig, RiskConfig
from src.market_data.types import Fill, OrderAck, OrderStatus, Position, Quote, Side
from src.risk.manager import RiskManager, InvariantViolation, RiskDecision, RiskCheckResult


@pytest.fixture
def config():
    return AgentConfig(
        symbol="TEST",
        market_making=MarketMakingConfig(
            max_position=5000,
            target_position=1000,
            min_quote_size=10,
            max_quote_size=1000,
            max_quote_age_ms=1000,
        ),
        risk=RiskConfig(
            max_daily_loss=Decimal("10000"),
            max_intraday_drawdown=Decimal("5000"),
            position_limit_buffer=0.9,
            loss_limit_buffer=0.9,
        ),
    )


@pytest.fixture
def risk_manager(config):
    return RiskManager(config)


@pytest.fixture
def position():
    return Position(symbol="TEST", quantity=Decimal("0"))


@pytest.fixture
def sample_quote():
    return Quote(
        order_id="",
        client_order_id="TEST_1",
        side=Side.BUY,
        price=Decimal("100.00"),
        size=Decimal("100"),
        timestamp=1_000_000_000,
    )


class TestPositionLimits:
    """Tests for position limit enforcement."""

    def test_allow_within_limit(self, risk_manager, position, sample_quote):
        position.quantity = Decimal("1000")
        # Effective limit = 5000 * 0.9 = 4500
        # Projected = 1000 + 100 = 1100 < 4500
        result = risk_manager.can_place_quote(sample_quote, position)
        assert result.result == RiskCheckResult.ALLOW

    def test_reject_buy_exceeds_limit(self, risk_manager, position, sample_quote):
        position.quantity = Decimal("4450")  # Near limit
        # Projected = 4450 + 100 = 4550 > 4500
        result = risk_manager.can_place_quote(sample_quote, position)
        assert result.result == RiskCheckResult.REJECT
        assert "position_limit" in result.reason.lower()

    def test_reject_sell_exceeds_limit(self, risk_manager, position):
        quote = Quote(
            order_id="",
            client_order_id="TEST_1",
            side=Side.SELL,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        position.quantity = Decimal("-4450")  # Near short limit
        result = risk_manager.can_place_quote(quote, position)
        assert result.result == RiskCheckResult.REJECT

    def test_max_allowed_size_calculation(self, risk_manager, position):
        position.quantity = Decimal("4000")
        quote = Quote(
            order_id="",
            client_order_id="TEST_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("1000"),
            timestamp=1_000_000_000,
        )
        result = risk_manager.can_place_quote(quote, position)
        assert result.result == RiskCheckResult.REJECT
        # Max allowed = 4500 - 4000 = 500
        assert result.max_allowed_size == 500


class TestLossLimits:
    """Tests for loss limit enforcement."""

    def test_allow_within_loss_limit(self, risk_manager, position, sample_quote):
        position.realized_pnl = Decimal("-4999")
        position.unrealized_pnl = Decimal("0")
        # Below both the 5000 drawdown and 9000 effective loss thresholds
        result = risk_manager.can_place_quote(sample_quote, position)
        assert result.result == RiskCheckResult.ALLOW

    def test_reject_at_drawdown_boundary(self, risk_manager, position, sample_quote):
        position.unrealized_pnl = Decimal("-5000")
        assert risk_manager.can_place_quote(sample_quote, position).result == RiskCheckResult.REJECT
        assert risk_manager.halted

    def test_reject_exceeds_loss_limit(self, risk_manager, position, sample_quote):
        position.realized_pnl = Decimal("-9500")
        position.unrealized_pnl = Decimal("0")
        # Total = -9500 < -9000
        result = risk_manager.can_place_quote(sample_quote, position)
        assert result.result == RiskCheckResult.REJECT
        assert "loss_limit" in result.reason.lower()


class TestQuoteSizeLimits:
    """Tests for quote size limits."""

    def test_reject_below_min(self, risk_manager, position):
        quote = Quote(
            order_id="",
            client_order_id="TEST_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("5"),  # Below min of 10
            timestamp=1_000_000_000,
        )
        result = risk_manager.can_place_quote(quote, position)
        assert result.result == RiskCheckResult.REJECT
        assert "minimum" in result.reason.lower()

    def test_reject_above_max(self, risk_manager, position):
        quote = Quote(
            order_id="",
            client_order_id="TEST_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("2000"),  # Above max of 1000
            timestamp=1_000_000_000,
        )
        result = risk_manager.can_place_quote(quote, position)
        assert result.result == RiskCheckResult.REJECT
        assert "maximum" in result.reason.lower()


class TestNoDoubleFill:
    """Tests for no double-fill invariant."""

    def test_first_fill_allowed(self, risk_manager, position):
        fill = Fill(
            fill_id="FILL_001",
            order_id="ORD_001",
            client_order_id="CL_001",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("100")
        assert "FILL_001" in risk_manager.filled_trade_ids

    def test_duplicate_fill_raises(self, risk_manager, position):
        fill = Fill(
            fill_id="FILL_001",
            order_id="ORD_001",
            client_order_id="CL_001",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)

        # Same fill_id again - should raise
        with pytest.raises(InvariantViolation) as exc_info:
            risk_manager.on_fill(fill, position)
        assert "DOUBLE FILL" in str(exc_info.value)

    def test_different_fill_id_allowed(self, risk_manager, position):
        fill1 = Fill(
            fill_id="FILL_001",
            order_id="ORD_001",
            client_order_id="CL_001",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        fill2 = Fill(
            fill_id="FILL_002",  # Different ID
            order_id="ORD_001",
            client_order_id="CL_001",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_001,
        )
        risk_manager.on_fill(fill1, position)
        risk_manager.on_fill(fill2, position)
        assert position.quantity == Decimal("200")


class TestPositionUpdate:
    """Tests for position updates from fills."""

    def test_buy_increases_long(self, risk_manager, position):
        fill = Fill(
            fill_id="F1",
            order_id="O1",
            client_order_id="C1",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("100")
        assert position.avg_entry_price == Decimal("100.00")

    def test_sell_decreases_long(self, risk_manager, position):
        # Start long
        position.quantity = Decimal("100")
        position.avg_entry_price = Decimal("100.00")

        fill = Fill(
            fill_id="F1",
            order_id="O1",
            client_order_id="C1",
            symbol="TEST",
            side=Side.SELL,
            price=Decimal("101.00"),
            size=Decimal("50"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("50")
        # Realized PnL = (101 - 100) * 50 = 50
        assert position.realized_pnl == Decimal("50")

    def test_sell_increases_short(self, risk_manager, position):
        fill = Fill(
            fill_id="F1",
            order_id="O1",
            client_order_id="C1",
            symbol="TEST",
            side=Side.SELL,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("-100")
        assert position.avg_entry_price == Decimal("100.00")

    def test_buy_covers_short(self, risk_manager, position):
        # Start short
        position.quantity = Decimal("-100")
        position.avg_entry_price = Decimal("100.00")

        fill = Fill(
            fill_id="F1",
            order_id="O1",
            client_order_id="C1",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("99.00"),
            size=Decimal("50"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("-50")
        # Realized PnL = (100 - 99) * 50 = 50
        assert position.realized_pnl == Decimal("50")

    def test_flip_long_to_short(self, risk_manager, position):
        # Start long 100 @ 100
        position.quantity = Decimal("100")
        position.avg_entry_price = Decimal("100.00")

        # Sell 150 @ 101 -> flips to short 50
        fill = Fill(
            fill_id="F1",
            order_id="O1",
            client_order_id="C1",
            symbol="TEST",
            side=Side.SELL,
            price=Decimal("101.00"),
            size=Decimal("150"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("-50")
        assert position.avg_entry_price == Decimal("101.00")  # New short entry
        # Realized on 100 @ 101 = (101-100)*100 = 100
        assert position.realized_pnl == Decimal("100")

    def test_flip_short_to_long(self, risk_manager, position):
        position.quantity = Decimal("-100")
        position.avg_entry_price = Decimal("100.00")

        fill = Fill(
            fill_id="F1",
            order_id="O1",
            client_order_id="C1",
            symbol="TEST",
            side=Side.BUY,
            price=Decimal("99.00"),
            size=Decimal("150"),
            timestamp=1_000_000_000,
        )
        risk_manager.on_fill(fill, position)
        assert position.quantity == Decimal("50")
        assert position.avg_entry_price == Decimal("99.00")
        assert position.realized_pnl == Decimal("100")  # (100-99)*100


class TestQuoteFreshness:
    """Tests for quote freshness checking."""

    def test_no_stale_quotes(self, risk_manager):
        quote = Quote(
            order_id="ORD_1",
            client_order_id="CL_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
            is_active=True,
        )
        risk_manager.register_active_quote(quote)

        # Current time = quote time + 500ms (less than 1000ms max age)
        now_ns = 1_000_000_000 + 500_000_000
        stale = risk_manager.check_quote_freshness(now_ns)
        assert stale == []

    def test_stale_quote_detected(self, risk_manager):
        quote = Quote(
            order_id="ORD_1",
            client_order_id="CL_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
            is_active=True,
        )
        risk_manager.register_active_quote(quote)

        # Current time = quote time + 1500ms (exceeds 1000ms max age)
        now_ns = 1_000_000_000 + 1_500_000_000
        stale = risk_manager.check_quote_freshness(now_ns)
        assert "ORD_1" in stale

    def test_inactive_quote_ignored(self, risk_manager):
        quote = Quote(
            order_id="ORD_1",
            client_order_id="CL_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
            is_active=False,
        )
        risk_manager.register_active_quote(quote)

        now_ns = 1_000_000_000 + 1_500_000_000
        stale = risk_manager.check_quote_freshness(now_ns)
        assert stale == []


class TestInvariantChecks:
    """Tests for comprehensive invariant checking."""

    def test_position_limit_violation(self, risk_manager, position):
        position.quantity = Decimal("5000")  # Exceeds effective limit of 4500
        violations = risk_manager.check_invariants(position)
        assert any("POSITION_LIMIT" in v for v in violations)

    def test_loss_limit_violation(self, risk_manager, position):
        position.realized_pnl = Decimal("-9500")
        position.unrealized_pnl = Decimal("0")
        violations = risk_manager.check_invariants(position)
        assert any("LOSS_LIMIT" in v for v in violations)

    def test_duplicate_client_order_ids(self, risk_manager):
        quote1 = Quote(
            order_id="ORD_1",
            client_order_id="CL_SAME",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
            is_active=True,
        )
        quote2 = Quote(
            order_id="ORD_2",
            client_order_id="CL_SAME",  # Duplicate
            side=Side.SELL,
            price=Decimal("100.01"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
            is_active=True,
        )
        risk_manager.register_active_quote(quote1)
        risk_manager.register_active_quote(quote2)

        violations = risk_manager.check_invariants(Position(symbol="TEST"))
        assert any("DUPLICATE_CLIENT_ORDER_IDS" in v for v in violations)

    def test_no_violations_when_clean(self, risk_manager, position):
        quote = Quote(
            order_id="ORD_1",
            client_order_id="CL_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
            is_active=True,
        )
        risk_manager.register_active_quote(quote)
        position.quantity = Decimal("100")

        violations = risk_manager.check_invariants(position)
        assert violations == []


class TestShouldPullAllQuotes:
    """Tests for pull-all-quotes logic."""

    def test_pull_on_loss_limit(self, risk_manager, position):
        position.realized_pnl = Decimal("-9500")
        assert risk_manager.should_pull_all_quotes(position)

    def test_pull_on_position_limit(self, risk_manager, position):
        position.quantity = Decimal("5000")
        assert risk_manager.should_pull_all_quotes(position)

    def test_pull_on_drawdown(self, risk_manager, position):
        risk_manager.peak_pnl = Decimal("1000")
        position.realized_pnl = Decimal("-4500")  # Drawdown = 5500 > 5000 limit
        assert risk_manager.should_pull_all_quotes(position)

    def test_no_pull_when_safe(self, risk_manager, position):
        position.quantity = Decimal("100")
        position.realized_pnl = Decimal("0")
        risk_manager.peak_pnl = Decimal("0")
        assert not risk_manager.should_pull_all_quotes(position)


class TestOrderAckTracking:
    """Tests for order acknowledgment tracking."""

    def test_ack_registers_order(self, risk_manager):
        ack = OrderAck(
            order_id="ORD_123",
            client_order_id="CL_123",
            status=OrderStatus.ACKNOWLEDGED,
            fills=(),
            timestamp=1_000_000_000,
            latency_ns=100_000,
        )
        risk_manager.on_order_ack(ack)
        assert "ORD_123" in risk_manager.acknowledged_order_ids

    def test_cancel_ack_removes_quote(self, risk_manager):
        quote = Quote(
            order_id="ORD_1",
            client_order_id="CL_1",
            side=Side.BUY,
            price=Decimal("100.00"),
            size=Decimal("100"),
            timestamp=1_000_000_000,
        )
        risk_manager.register_active_quote(quote)

        ack = OrderAck(
            order_id="ORD_1",
            client_order_id="CL_1",
            status=OrderStatus.CANCELLED,
            fills=(),
            timestamp=1_000_000_000,
            latency_ns=100_000,
        )
        risk_manager.on_cancel_ack(ack)
        assert "ORD_1" not in risk_manager.active_quotes