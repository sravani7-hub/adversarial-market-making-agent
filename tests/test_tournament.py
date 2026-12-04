from decimal import Decimal
from types import SimpleNamespace
import pytest
from src.config import load_config
from src.market_data.types import Side
from src.simulation.opponents import OpponentFlow
from src.simulation.tournament import run_tournament

def test_informed_rejects_unprofitable_quote():
    flow = OpponentFlow(42, 1.0)
    q = SimpleNamespace(side=Side.SELL, price=Decimal("101"), size=100)
    assert flow.select([q], Decimal("100"), Decimal("100"), Decimal("100.1"), Decimal(".01"))[1] is None
    q.price = Decimal("100.05")
    assert flow.select([q], Decimal("100"), Decimal("100"), Decimal("100.1"), Decimal(".01"))[1] is q

@pytest.mark.parametrize("toxicity", [0.0, 0.3, 0.8])
def test_tournament_reproducibility(toxicity):
    cfg = load_config("config.yaml")
    cfg.exchange.adverse_selection_probability = toxicity
    cfg.agent.run_duration_seconds = 10
    first = run_tournament(cfg)
    assert first == run_tournament(cfg)
    assert not first["invariant_violations"]
    assert abs(first["position"]) <= cfg.effective_max_position
    assert sum(first["opponents"].values()) > 0
