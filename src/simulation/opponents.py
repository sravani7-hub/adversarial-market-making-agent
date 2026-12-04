"""Deterministic local opponent flow; not an official tournament adapter."""
from dataclasses import dataclass, field
from decimal import Decimal
from random import Random

from src.market_data.types import Side


@dataclass
class OpponentFlow:
    seed: int
    toxicity: float
    rng: Random = field(init=False)

    def __post_init__(self):
        self.rng = Random(self.seed + 7919)

    def select(self, quotes, mid, previous_mid, future_mid, tick):
        """Return one executable maker quote and quantity, or no trade.

        Informed flow sees the next synthetic mid; noise has a finite
        willingness to cross; momentum uses only observed price changes.
        """
        draw = self.rng.random()
        if draw < self.toxicity:
            kind = "informed"
            side = Side.SELL if future_mid > mid else Side.BUY
            limit = future_mid
        elif draw < self.toxicity + (1 - self.toxicity) * 0.25:
            kind = "momentum"
            side = Side.SELL if mid > previous_mid else Side.BUY
            limit = mid + tick * 3 if side == Side.SELL else mid - tick * 3
        else:
            kind = "noise"
            side = self.rng.choice((Side.BUY, Side.SELL))
            distance = tick * Decimal(str(self.rng.randint(1, 8)))
            limit = mid + distance if side == Side.SELL else mid - distance
        eligible = [q for q in quotes if q.side == side and q.size > 0
                    and (q.price <= limit if side == Side.SELL else q.price >= limit)]
        if not eligible:
            return kind, None, Decimal("0")
        quote = min(eligible, key=lambda q: q.price) if side == Side.SELL else max(eligible, key=lambda q: q.price)
        return kind, quote, min(Decimal(str(quote.size)), Decimal(str(self.rng.randint(10, 100))))
