"""Market data ingestion and order book management."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Iterator

from src.market_data.types import Level, OrderBookSnapshot, Side, Trade


@dataclass(slots=True)
class OrderBook:
    """Mutable order book for building snapshots."""

    symbol: str
    bids: dict[Decimal, Decimal] = field(default_factory=dict)  # price -> size
    asks: dict[Decimal, Decimal] = field(default_factory=dict)
    sequence: int = 0
    last_update_ns: int = 0

    def apply_delta(self, side: Side, price: Decimal, size: Decimal) -> None:
        """Apply a price level update (size=0 means remove)."""
        book = self.bids if side == Side.BUY else self.asks
        if size == 0:
            book.pop(price, None)
        else:
            book[price] = size
        self.sequence += 1

    def apply_trade(self, trade: Trade) -> None:
        """Update book after a trade (reduce size on aggressor side)."""
        book = self.asks if trade.side == Side.BUY else self.bids
        if trade.price in book:
            remaining = book[trade.price] - trade.size
            if remaining <= 0:
                book.pop(trade.price, None)
            else:
                book[trade.price] = remaining
        self.sequence += 1

    def snapshot(self, timestamp: int) -> OrderBookSnapshot:
        """Create an immutable snapshot."""
        # Sort bids descending (best first), asks ascending (best first)
        sorted_bids = tuple(
            Level(price=p, size=s)
            for p, s in sorted(self.bids.items(), key=lambda x: x[0], reverse=True)
        )
        sorted_asks = tuple(
            Level(price=p, size=s)
            for p, s in sorted(self.asks.items(), key=lambda x: x[0])
        )
        return OrderBookSnapshot(
            timestamp=timestamp,
            symbol=self.symbol,
            bids=sorted_bids,
            asks=sorted_asks,
            sequence=self.sequence,
        )

    def clear(self) -> None:
        """Clear the order book."""
        self.bids.clear()
        self.asks.clear()
        self.sequence = 0


@dataclass(slots=True)
class MarketDataFeed:
    """Simulated market data feed for testing."""

    symbol: str
    initial_mid: Decimal
    tick_size: Decimal
    volatility: Decimal = Decimal("0.001")  # per tick
    drift: Decimal = Decimal("0")
    seed: int = 42
    _rng: Any = field(default=None, init=False, repr=False)
    _mid: Decimal = field(default=Decimal("0"), init=False, repr=False)
    _book: OrderBook = field(init=False, repr=False)

    def __post_init__(self) -> None:
        import random
        self._rng = random.Random(self.seed)
        self._mid = self.initial_mid
        self._book = OrderBook(self.symbol)
        self._initialize_book()

    def _initialize_book(self) -> None:
        """Initialize with a reasonable spread."""
        spread = self.tick_size * 2
        bid = self._mid - spread / 2
        ask = self._mid + spread / 2
        self._book.apply_delta(Side.BUY, bid, Decimal("1000"))
        self._book.apply_delta(Side.SELL, ask, Decimal("1000"))

    def next_tick(self, timestamp: int) -> tuple[OrderBookSnapshot, list[Trade]]:
        """Generate next market tick with possible trades."""
        # Evolve mid price
        shock = Decimal(str(self._rng.gauss(0, float(self.volatility))))
        self._mid += self.drift + shock

        # Ensure positive price
        if self._mid <= 0:
            self._mid = self.tick_size

        # Update spread (mean-reverting)
        base_spread = self.tick_size * 2
        spread_shock = Decimal(str(self._rng.gauss(0, float(self.tick_size))))
        spread = max(base_spread, base_spread + spread_shock)

        bid = self._round_tick(self._mid - spread / 2)
        ask = self._round_tick(self._mid + spread / 2)

        # Update book
        self._book.apply_delta(Side.BUY, bid, Decimal(str(self._rng.randint(500, 2000))))
        self._book.apply_delta(Side.SELL, ask, Decimal(str(self._rng.randint(500, 2000))))

        # Generate random trades
        trades = self._generate_trades(timestamp)

        # Apply trades to book
        for trade in trades:
            self._book.apply_trade(trade)

        snapshot = self._book.snapshot(timestamp)
        return snapshot, trades

    def _generate_trades(self, timestamp: int) -> list[Trade]:
        """Generate synthetic trades."""
        trades = []
        num_trades = self._rng.randint(0, 3)

        for _ in range(num_trades):
            side = Side.BUY if self._rng.random() < 0.5 else Side.SELL
            price = self._round_tick(
                self._mid + (self.tick_size if side == Side.BUY else -self.tick_size)
            )
            size = Decimal(str(self._rng.randint(10, 100)))
            trade_id = f"T{timestamp}_{self._rng.randint(10000, 99999)}"
            trades.append(Trade(
                timestamp=timestamp,
                symbol=self.symbol,
                price=price,
                size=size,
                side=side,
                trade_id=trade_id,
            ))

        return trades

    def _round_tick(self, price: Decimal) -> Decimal:
        """Round to nearest tick."""
        ticks = (price / self.tick_size).quantize(Decimal("1"))
        return ticks * self.tick_size


@dataclass(slots=True)
class RingBuffer:
    """Fixed-size ring buffer for time-series data."""

    capacity: int
    data: list = field(default_factory=list)
    _index: int = 0
    _full: bool = False

    def push(self, value) -> None:
        if len(self.data) < self.capacity:
            self.data.append(value)
        else:
            self.data[self._index] = value
            self._index = (self._index + 1) % self.capacity
            self._full = True

    def __len__(self) -> int:
        return len(self.data)

    def __iter__(self) -> Iterator:
        if not self._full:
            return iter(self.data)
        return iter(self.data[self._index:] + self.data[:self._index])

    def latest(self):
        if not self.data:
            return None
        if not self._full:
            return self.data[-1]
        return self.data[(self._index - 1) % self.capacity]

    def clear(self) -> None:
        self.data.clear()
        self._index = 0
        self._full = False