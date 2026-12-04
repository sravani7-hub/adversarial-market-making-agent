"""Regression tests for risk reservations, expiry and deterministic stress runs."""
from decimal import Decimal

import pytest

from src.agent import run_simulation
from src.config import load_config
from src.execution.exchange import OrderBook
from src.market_data.types import Order, OrderType, Position, Quote, Side, TimeInForce
from src.risk.manager import RiskManager, RiskCheckResult


def test_outstanding_exposure_reserved():
    config = load_config("config.yaml")
    risk = RiskManager(config)
    position = Position(symbol=config.agent.symbol, quantity=Decimal(str(config.effective_max_position - 100)))
    risk.register_active_quote(Quote("a", "a", Side.BUY, Decimal("100"), Decimal("100"), 0))
    quote = Quote("b", "b", Side.BUY, Decimal("100"), Decimal("100"), 0)
    assert risk.can_place_quote(quote, position).result == RiskCheckResult.REJECT


def test_expiry_boundary():
    book = OrderBook()
    book.add(Order("a", "a", "ASSET-USD", Side.BUY, Decimal("100"), Decimal("100"),
                   OrderType.LIMIT, TimeInForce.GTC, 0))
    book.expire(999_999_999)
    assert "a" in book.order_index
    book.expire(1_000_000_000)
    assert "a" not in book.order_index


def test_loss_halt_is_latched():
    config = load_config("config.yaml")
    risk = RiskManager(config)
    position = Position(symbol=config.agent.symbol, unrealized_pnl=-Decimal(str(config.effective_max_loss)))
    assert risk.should_pull_all_quotes(position)
    position.unrealized_pnl = Decimal("0")
    assert risk.should_pull_all_quotes(position)


@pytest.mark.parametrize("seed", [42, 101, 202, 303])
@pytest.mark.parametrize("toxicity", [0.0, 0.3, 0.8])
def test_stress(seed, toxicity):
    config = load_config("config.yaml")
    config.agent.seed = seed
    config.agent.run_duration_seconds = 60
    config.exchange.adverse_selection_probability = toxicity
    first = run_simulation(config)
    second = run_simulation(config)
    assert first == second
    assert abs(first["position"]) <= config.effective_max_position
    assert not first["invariant_violations"]
