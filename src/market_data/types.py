"""Core market data types and data structures."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Final


class Side(Enum):
    """Order/trade side."""
    BUY = "BUY"
    SELL = "SELL"

    @property
    def opposite(self) -> Side:
        return Side.SELL if self == Side.BUY else Side.BUY

    @property
    def sign(self) -> int:
        return 1 if self == Side.BUY else -1


class OrderType(Enum):
    """Order type."""
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class TimeInForce(Enum):
    """Time in force."""
    GTC = "GTC"  # Good Till Cancelled
    IOC = "IOC"  # Immediate Or Cancel
    FOK = "FOK"  # Fill Or Kill


class OrderStatus(Enum):
    """Order status."""
    PENDING = "PENDING"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True, slots=True)
class Level:
    """Order book price level."""
    price: Decimal
    size: Decimal

    def __post_init__(self) -> None:
        if self.price <= 0:
            raise ValueError("Price must be positive")
        if self.size < 0:
            raise ValueError("Size cannot be negative")


@dataclass(frozen=True, slots=True)
class OrderBookSnapshot:
    """Immutable order book snapshot."""
    timestamp: int  # nanoseconds since epoch
    symbol: str
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    sequence: int

    @property
    def best_bid(self) -> Level | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> Level | None:
        return self.asks[0] if self.asks else None

    @property
    def mid_price(self) -> Decimal | None:
        if self.best_bid and self.best_ask:
            return (self.best_bid.price + self.best_ask.price) / 2
        return None

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid and self.best_ask:
            return self.best_ask.price - self.best_bid.price
        return None

    @property
    def bid_size(self) -> Decimal:
        return self.best_bid.size if self.best_bid else Decimal("0")

    @property
    def ask_size(self) -> Decimal:
        return self.best_ask.size if self.best_ask else Decimal("0")


@dataclass(frozen=True, slots=True)
class Trade:
    """Executed trade."""
    timestamp: int
    symbol: str
    price: Decimal
    size: Decimal
    side: Side  # Aggressor side
    trade_id: str

    def __post_init__(self) -> None:
        if self.price <= 0:
            raise ValueError("Price must be positive")
        if self.size < 0:
            raise ValueError("Size cannot be negative")


@dataclass(slots=True)
class Order:
    """Order request."""
    order_id: str
    client_order_id: str
    symbol: str
    side: Side
    price: Decimal
    size: Decimal
    order_type: OrderType
    time_in_force: TimeInForce
    timestamp: int

    def __post_init__(self) -> None:
        if self.price <= 0:
            raise ValueError("Price must be positive")
        if self.size < 0:
            raise ValueError("Size cannot be negative")


@dataclass(frozen=True, slots=True)
class Fill:
    """Order fill/execution."""
    fill_id: str
    order_id: str
    client_order_id: str
    symbol: str
    side: Side
    price: Decimal
    size: Decimal
    timestamp: int
    liquidity_flag: str = ""  # "M" for maker, "T" for taker

    def __post_init__(self) -> None:
        if self.price <= 0:
            raise ValueError("Price must be positive")
        if self.size <= 0:
            raise ValueError("Size must be positive")


@dataclass(frozen=True, slots=True)
class OrderAck:
    """Order acknowledgment from exchange."""
    order_id: str
    client_order_id: str
    status: OrderStatus
    fills: tuple[Fill, ...]
    timestamp: int
    latency_ns: int
    reject_reason: str = ""


@dataclass(frozen=True, slots=True)
class CancelAck:
    """Cancel acknowledgment from exchange."""
    order_id: str
    success: bool
    timestamp: int
    latency_ns: int
    reason: str = ""


@dataclass(slots=True)
class Position:
    """Current inventory position."""
    symbol: str
    quantity: Decimal = Decimal("0")
    avg_entry_price: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    last_update: int = 0

    @property
    def is_long(self) -> bool:
        return self.quantity > 0

    @property
    def is_short(self) -> bool:
        return self.quantity < 0

    @property
    def is_flat(self) -> bool:
        return self.quantity == 0


@dataclass(slots=True)
class Quote:
    """Active quote on the book."""
    order_id: str
    client_order_id: str
    side: Side
    price: Decimal
    size: Decimal
    timestamp: int
    is_active: bool = True

    def __post_init__(self) -> None:
        if self.price <= 0:
            raise ValueError("Price must be positive")
        if self.size <= 0:
            raise ValueError("Size must be positive")


@dataclass(slots=True)
class MarketState:
    """Aggregated market microstructure state."""
    symbol: str
    mid_price: Decimal
    spread: Decimal
    bid_size: Decimal
    ask_size: Decimal
    volume_imbalance: Decimal
    volatility_ewma: Decimal
    vpin: Decimal
    last_trade_price: Decimal
    last_trade_side: Side
    timestamp: int


# Constants
NANOS_PER_SECOND: Final[int] = 1_000_000_000
NANOS_PER_MILLISECOND: Final[int] = 1_000_000
NANOS_PER_MICROSECOND: Final[int] = 1_000