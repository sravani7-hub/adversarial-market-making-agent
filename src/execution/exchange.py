"""Simulated exchange for deterministic testing."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Iterator

from src.config import ExchangeConfig
from src.market_data.types import (
    CancelAck,
    Fill,
    Level,
    Order,
    OrderAck,
    OrderBookSnapshot,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
    Trade,
)


@dataclass(slots=True)
class LatencyModel:
    """Models exchange latency distribution."""

    base_us: int
    jitter_us: int
    seed: int = 42
    _rng: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        import random
        self._rng = random.Random(self.seed)

    def sample_ns(self) -> int:
        """Sample latency in nanoseconds."""
        base_ns = self.base_us * 1_000
        jitter_ns = int(self._rng.gauss(0, self.jitter_us * 1_000))
        return max(1, base_ns + jitter_ns)


@dataclass(slots=True)
class OrderBook:
    """Price-time priority order book."""

    bids: dict[Decimal, list[Order]] = field(default_factory=dict)  # price -> list of orders
    asks: dict[Decimal, list[Order]] = field(default_factory=dict)
    order_index: dict[str, tuple[Side, Decimal]] = field(default_factory=dict)  # order_id -> (side, price)

    def add(self, order: Order) -> None:
        """Add order to book."""
        book = self.bids if order.side == Side.BUY else self.asks
        if order.price not in book:
            book[order.price] = []
        book[order.price].append(order)
        self.order_index[order.order_id] = (order.side, order.price)

    def cancel(self, order_id: str) -> bool:
        """Cancel order by ID. Returns True if found and cancelled."""
        if order_id not in self.order_index:
            return False

        side, price = self.order_index[order_id]
        book = self.bids if side == Side.BUY else self.asks

        if price in book:
            book[price] = [o for o in book[price] if o.order_id != order_id]
            if not book[price]:
                del book[price]

        del self.order_index[order_id]
        return True

    def expire(self, timestamp: int, ttl_ns: int = 1_000_000_000) -> None:
        for book in (self.bids, self.asks):
            for orders in list(book.values()):
                for order in orders[:]:
                    if timestamp - order.timestamp >= ttl_ns:
                        self.cancel(order.order_id)

    def match(self, order: Order) -> list[Fill]:
        """Match incoming order against book. Returns list of fills."""
        self.expire(order.timestamp)
        fills = []
        remaining = order.size

        if order.order_type == OrderType.MARKET:
            # Market orders cross the spread
            if order.side == Side.BUY:
                fills, remaining = self._match_market_buy(order, remaining)
            else:
                fills, remaining = self._match_market_sell(order, remaining)
        else:
            # Limit orders
            if order.side == Side.BUY:
                fills, remaining = self._match_limit_buy(order, remaining)
            else:
                fills, remaining = self._match_limit_sell(order, remaining)

        return fills

    def _match_market_buy(self, order: Order, remaining: Decimal) -> tuple[list[Fill], Decimal]:
        """Match market buy order."""
        fills = []
        # Sort asks ascending (best ask first)
        for price in sorted(self.asks.keys()):
            if remaining <= 0:
                break
            orders_at_price = self.asks[price]
            for resting_order in orders_at_price[:]:  # Copy to allow modification
                if remaining <= 0:
                    break
                fill_size = min(remaining, resting_order.size)
                fills.append(Fill(
                    fill_id=f"FILL_{order.timestamp}_{order.order_id}_{resting_order.order_id}_{len(fills)}",
                    order_id=order.order_id,
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    side=Side.BUY,
                    price=price,
                    size=fill_size,
                    timestamp=order.timestamp,
                    liquidity_flag="T",  # Taker
                ))
                remaining -= fill_size
                resting_order.size -= fill_size
                if resting_order.size == 0:
                    orders_at_price.remove(resting_order)
                    del self.order_index[resting_order.order_id]
            if not orders_at_price:
                del self.asks[price]
        return fills, remaining

    def _match_market_sell(self, order: Order, remaining: Decimal) -> tuple[list[Fill], Decimal]:
        """Match market sell order."""
        fills = []
        for price in sorted(self.bids.keys(), reverse=True):
            if remaining <= 0:
                break
            orders_at_price = self.bids[price]
            for resting_order in orders_at_price[:]:
                if remaining <= 0:
                    break
                fill_size = min(remaining, resting_order.size)
                fills.append(Fill(
                    fill_id=f"FILL_{order.timestamp}_{order.order_id}_{resting_order.order_id}_{len(fills)}",
                    order_id=order.order_id,
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    side=Side.SELL,
                    price=price,
                    size=fill_size,
                    timestamp=order.timestamp,
                    liquidity_flag="T",
                ))
                remaining -= fill_size
                resting_order.size -= fill_size
                if resting_order.size == 0:
                    orders_at_price.remove(resting_order)
                    del self.order_index[resting_order.order_id]
            if not orders_at_price:
                del self.bids[price]
        return fills, remaining

    def _match_limit_buy(self, order: Order, remaining: Decimal) -> tuple[list[Fill], Decimal]:
        """Match limit buy order."""
        fills = []
        # Can only match against asks <= limit price
        for price in sorted(self.asks.keys()):
            if price > order.price:
                break
            if remaining <= 0:
                break
            orders_at_price = self.asks[price]
            for resting_order in orders_at_price[:]:
                if remaining <= 0:
                    break
                fill_size = min(remaining, resting_order.size)
                fills.append(Fill(
                    fill_id=f"FILL_{order.timestamp}_{order.order_id}_{resting_order.order_id}_{len(fills)}",
                    order_id=order.order_id,
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    side=Side.BUY,
                    price=price,
                    size=fill_size,
                    timestamp=order.timestamp,
                    liquidity_flag="T",
                ))
                remaining -= fill_size
                resting_order.size -= fill_size
                if resting_order.size == 0:
                    orders_at_price.remove(resting_order)
                    del self.order_index[resting_order.order_id]
            if not orders_at_price:
                del self.asks[price]
        return fills, remaining

    def _match_limit_sell(self, order: Order, remaining: Decimal) -> tuple[list[Fill], Decimal]:
        """Match limit sell order."""
        fills = []
        for price in sorted(self.bids.keys(), reverse=True):
            if price < order.price:
                break
            if remaining <= 0:
                break
            orders_at_price = self.bids[price]
            for resting_order in orders_at_price[:]:
                if remaining <= 0:
                    break
                fill_size = min(remaining, resting_order.size)
                fills.append(Fill(
                    fill_id=f"FILL_{order.timestamp}_{order.order_id}_{resting_order.order_id}_{len(fills)}",
                    order_id=order.order_id,
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    side=Side.SELL,
                    price=price,
                    size=fill_size,
                    timestamp=order.timestamp,
                    liquidity_flag="T",
                ))
                remaining -= fill_size
                resting_order.size -= fill_size
                if resting_order.size == 0:
                    orders_at_price.remove(resting_order)
                    del self.order_index[resting_order.order_id]
            if not orders_at_price:
                del self.bids[price]
        return fills, remaining

    def snapshot(self, symbol: str, timestamp: int, sequence: int) -> OrderBookSnapshot:
        """Create snapshot of current book."""
        sorted_bids = tuple(
            Level(price=p, size=sum(o.size for o in orders))
            for p, orders in sorted(self.bids.items(), key=lambda x: x[0], reverse=True)
        )
        sorted_asks = tuple(
            Level(price=p, size=sum(o.size for o in orders))
            for p, orders in sorted(self.asks.items(), key=lambda x: x[0])
        )
        return OrderBookSnapshot(
            timestamp=timestamp,
            symbol=symbol,
            bids=sorted_bids,
            asks=sorted_asks,
            sequence=sequence,
        )

    def best_bid(self) -> Level | None:
        if not self.bids:
            return None
        best_price = max(self.bids.keys())
        return Level(price=best_price, size=sum(o.size for o in self.bids[best_price]))

    def best_ask(self) -> Level | None:
        if not self.asks:
            return None
        best_price = min(self.asks.keys())
        return Level(price=best_price, size=sum(o.size for o in self.asks[best_price]))


@dataclass(slots=True)
class SimulatedExchange:
    """Deterministic simulated exchange for testing."""

    config: ExchangeConfig
    book: OrderBook = field(default_factory=OrderBook)
    latency_model: LatencyModel = field(init=False)
    sequence: int = 0
    trade_counter: int = 0
    _adverse_selection_rng: any = field(default=None, init=False)
    _fill_rng: any = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.latency_model = LatencyModel(
            base_us=self.config.base_latency_us,
            jitter_us=self.config.latency_jitter_us,
            seed=self.config.seed,
        )
        import random
        self._adverse_selection_rng = random.Random(self.config.seed + 2000)
        self._fill_rng = random.Random(self.config.seed + 2000)

    def submit_order(self, order: Order) -> OrderAck:
        """Submit order to exchange."""
        latency_ns = self.latency_model.sample_ns()
        self.sequence += 1
        order = replace(order, timestamp=order.timestamp + latency_ns)

        # Match order
        fills = self.book.match(order)

        # Simulate a maker fill when a resting quote is selected by incoming flow.
        if (
            not fills
            and order.order_type == OrderType.LIMIT
            and order.time_in_force == TimeInForce.GTC
            and self._fill_rng.random() < self.config.fill_probability
        ):
            self.trade_counter += 1
            fills = [Fill(
                fill_id=f"MAKER_FILL_{self.trade_counter}",
                order_id=order.order_id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                price=order.price,
                size=min(order.size, Decimal(str(self._fill_rng.randint(10, 100)))),
                timestamp=order.timestamp,
                liquidity_flag="M",
            )]

        # Determine status
        if fills:
            total_filled = sum(f.size for f in fills)
            if total_filled >= order.size:
                status = OrderStatus.FILLED
            else:
                status = OrderStatus.PARTIAL
                # Add remaining to book if limit order
                if order.order_type == OrderType.LIMIT and order.time_in_force == TimeInForce.GTC:
                    self.book.add(replace(order, size=order.size - total_filled))
        else:
            status = OrderStatus.ACKNOWLEDGED
            if order.order_type == OrderType.LIMIT and order.time_in_force == TimeInForce.GTC:
                self.book.add(order)
            elif order.order_type == OrderType.MARKET:
                status = OrderStatus.REJECTED  # Market order with no liquidity

        return OrderAck(
            order_id=order.order_id,
            client_order_id=order.client_order_id,
            status=status,
            fills=tuple(fills),
            timestamp=order.timestamp,
            latency_ns=latency_ns,
        )

    def cancel_order(self, order_id: str, timestamp: int) -> CancelAck:
        """Cancel order."""
        latency_ns = self.latency_model.sample_ns()
        self.sequence += 1
        cancel_ts = timestamp + latency_ns

        success = self.book.cancel(order_id)

        return CancelAck(
            order_id=order_id,
            success=success,
            timestamp=cancel_ts,
            latency_ns=latency_ns,
            reason="" if success else "Order not found",
        )

    def get_snapshot(self, symbol: str, timestamp: int) -> OrderBookSnapshot:
        """Get current order book snapshot."""
        return self.book.snapshot(symbol, timestamp, self.sequence)

    def simulate_adverse_fill(
        self,
        quote_side: Side,
        quote_price: Decimal,
        quote_size: Decimal,
        timestamp: int,
    ) -> Fill | None:
        """Simulate an adverse selection fill (informed trader hitting our quote)."""
        if self._adverse_selection_rng.random() >= self.config.adverse_selection_probability:
            return None

        # Report the maker side, not the aggressor side.
        fill_side = quote_side
        self.trade_counter += 1
        return Fill(
            fill_id=f"ADV_FILL_{self.trade_counter}",
            order_id=f"QUOTE_{quote_side.value}_{quote_price}",
            client_order_id=f"QUOTE_{quote_side.value}_{quote_price}",
            symbol="ASSET-USD",
            side=fill_side,
            price=quote_price,
            size=min(quote_size, Decimal(str(self._adverse_selection_rng.randint(10, 100)))),
            timestamp=timestamp,
            liquidity_flag="M",  # We're the maker
        )