"""Risk management and invariant enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from src.config import AgentConfig, RiskConfig
from src.market_data.types import Fill, OrderAck, OrderStatus, Position, Quote, Side


class RiskCheckResult(Enum):
    """Result of a risk check."""
    ALLOW = "ALLOW"
    REJECT = "REJECT"
    WARN = "WARN"


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """Decision from risk manager."""
    result: RiskCheckResult
    reason: str = ""
    max_allowed_size: int | None = None


class InvariantViolation(Exception):
    """Raised when a hard invariant is violated."""
    pass


@dataclass(slots=True)
class RiskManager:
    """Enforces risk limits and system invariants."""

    config: AgentConfig
    active_quotes: dict[str, Quote] = None
    filled_trade_ids: set[str] = None
    acknowledged_order_ids: set[str] = None
    daily_realized_pnl: Decimal = Decimal("0")
    peak_pnl: Decimal = Decimal("0")
    halted: bool = False

    def __post_init__(self) -> None:
        if self.active_quotes is None:
            self.active_quotes = {}
        if self.filled_trade_ids is None:
            self.filled_trade_ids = set()
        if self.acknowledged_order_ids is None:
            self.acknowledged_order_ids = set()

    def can_place_quote(self, quote: Quote, position: Position) -> RiskDecision:
        """Check if a quote can be placed."""
        # 1. Position limit check
        projected_qty = self._projected_quantity(quote, position)
        effective_limit = self.config.effective_max_position
        if abs(projected_qty) > effective_limit:
            return RiskDecision(
                RiskCheckResult.REJECT,
                f"position_limit: projected {projected_qty} > limit {effective_limit}",
                max_allowed_size=self._max_allowed_size_for_side(quote.side, position, effective_limit),
            )

        # 2. Loss limit check
        total_pnl = position.realized_pnl + position.unrealized_pnl
        if self.should_pull_all_quotes(position):
            return RiskDecision(
                RiskCheckResult.REJECT,
                f"loss_limit breached: PnL {total_pnl} < limit {-self.config.effective_max_loss}",
            )

        # 3. Quote size limits
        if quote.size < self.config.market_making.min_quote_size:
            return RiskDecision(
                RiskCheckResult.REJECT,
                f"Quote size {quote.size} below minimum {self.config.market_making.min_quote_size}",
            )
        if quote.size > self.config.market_making.max_quote_size:
            return RiskDecision(
                RiskCheckResult.REJECT,
                f"Quote size {quote.size} above maximum {self.config.market_making.max_quote_size}",
            )

        # 4. Price sanity (bid < ask for both sides)
        # This is checked in quote engine

        # 5. Quote not too aggressive (crossing spread)
        # This would be checked against current market state

        return RiskDecision(RiskCheckResult.ALLOW)

    def _projected_quantity(self, quote: Quote, position: Position) -> Decimal:
        """Calculate projected position after quote fill."""
        reserved = sum(q.size for q in self.active_quotes.values() if q.is_active and q.side == quote.side and q.order_id != quote.order_id)
        if quote.side == Side.BUY:
            return position.quantity + reserved + quote.size
        return position.quantity - reserved - quote.size

    def _max_allowed_size_for_side(
        self, side: Side, position: Position, limit: int
    ) -> int:
        """Calculate max allowed quote size for a side."""
        reserved = sum(q.size for q in self.active_quotes.values() if q.is_active and q.side == side)
        if side == Side.BUY:
            return max(0, int(limit - position.quantity - reserved))
        return max(0, int(limit + position.quantity - reserved))

    def on_order_ack(self, ack: OrderAck) -> None:
        """Process order acknowledgment."""
        if ack.status == OrderStatus.ACKNOWLEDGED:
            self.acknowledged_order_ids.add(ack.order_id)
            # Track active quote
            for quote in self.active_quotes.values():
                if quote.client_order_id == ack.client_order_id:
                    quote.order_id = ack.order_id
                    break

    def on_cancel_ack(self, ack: OrderAck) -> None:
        """Process cancel acknowledgment."""
        self.active_quotes.pop(ack.order_id, None)

    def on_fill(self, fill: Fill, position: Position) -> None:
        """Process a fill and update position."""
        # INVARIANT: No double-fill
        if fill.fill_id in self.filled_trade_ids:
            raise InvariantViolation(f"DOUBLE FILL DETECTED: {fill.fill_id}")
        self.filled_trade_ids.add(fill.fill_id)

        # Update position
        self._update_position(fill, position)

        # Fully filled quotes are no longer active.
        quote = self.active_quotes.get(fill.order_id)
        if quote is not None:
            quote.size -= fill.size
            if quote.size <= 0:
                self.active_quotes.pop(fill.order_id, None)

        # Update daily PnL tracking
        self.daily_realized_pnl = position.realized_pnl
        if position.realized_pnl > self.peak_pnl:
            self.peak_pnl = position.realized_pnl

        # Check drawdown
        drawdown = self.peak_pnl - position.realized_pnl
        if drawdown > self.config.risk.max_intraday_drawdown:
            # This is a warning, not a hard stop (handled by quote pulling)
            pass

    def _update_position(self, fill: Fill, position: Position) -> None:
        """Update position from fill."""
        if fill.side == Side.BUY:
            # Buying increases position
            new_qty = position.quantity + fill.size
            if position.quantity >= 0:
                # Adding to long or reducing short
                position.avg_entry_price = (
                    (position.avg_entry_price * position.quantity + fill.price * fill.size) / new_qty
                    if new_qty != 0 else Decimal("0")
                )
            else:
                # Reducing short position
                realized = (position.avg_entry_price - fill.price) * min(fill.size, -position.quantity)
                position.realized_pnl += realized
                if new_qty > 0:
                    # Flipped to long
                    position.avg_entry_price = fill.price
        else:
            # Selling decreases position
            new_qty = position.quantity - fill.size
            if position.quantity <= 0:
                # Adding to short or reducing long
                position.avg_entry_price = (
                    (position.avg_entry_price * -position.quantity + fill.price * fill.size) / -new_qty
                    if new_qty != 0 else Decimal("0")
                )
            else:
                # Reducing long position
                realized = (fill.price - position.avg_entry_price) * min(fill.size, position.quantity)
                position.realized_pnl += realized
                if new_qty < 0:
                    # Flipped to short
                    position.avg_entry_price = fill.price

        position.quantity = new_qty
        position.last_update = fill.timestamp

    def check_quote_freshness(self, now_ns: int) -> list[str]:
        """Return order_ids of stale quotes to cancel."""
        stale = []
        max_age_ns = self.config.market_making.max_quote_age_ms * 1_000_000
        for oid, quote in self.active_quotes.items():
            if quote.is_active and (now_ns - quote.timestamp) >= max_age_ns:
                stale.append(oid)
        return stale

    def check_invariants(self, position: Position) -> list[str]:
        """Check all hard invariants, return list of violations."""
        violations = []

        # Position limit
        if abs(position.quantity) > self.config.effective_max_position:
            violations.append(
                f"POSITION_LIMIT: {position.quantity} > {self.config.effective_max_position}"
            )

        # Loss limit
        total_pnl = position.realized_pnl + position.unrealized_pnl
        if total_pnl < -self.config.effective_max_loss:
            violations.append(f"LOSS_LIMIT: PnL {total_pnl} < {-self.config.effective_max_loss}")

        # No duplicate order IDs in active quotes
        client_ids = [q.client_order_id for q in self.active_quotes.values()]
        if len(client_ids) != len(set(client_ids)):
            violations.append("DUPLICATE_CLIENT_ORDER_IDS")

        return violations

    def should_pull_all_quotes(self, position: Position) -> bool:
        """Determine if all quotes should be pulled."""
        total_pnl = position.realized_pnl + position.unrealized_pnl
        self.peak_pnl = max(self.peak_pnl, total_pnl)
        if (total_pnl <= -self.config.effective_max_loss
                or self.peak_pnl - total_pnl >= self.config.risk.max_intraday_drawdown
                or abs(position.quantity) > self.config.effective_max_position):
            self.halted = True
        return self.halted

    def register_active_quote(self, quote: Quote) -> None:
        """Register a newly placed quote."""
        self.active_quotes[quote.order_id] = quote

    def unregister_quote(self, order_id: str) -> Quote | None:
        """Unregister a quote (cancelled/filled)."""
        return self.active_quotes.pop(order_id, None)

    def get_active_quotes(self) -> list[Quote]:
        """Get all active quotes."""
        return list(self.active_quotes.values())

    def reset_daily(self) -> None:
        """Reset daily tracking (call at start of new day)."""
        self.daily_realized_pnl = Decimal("0")
        self.peak_pnl = Decimal("0")
        self.halted = False
        self.filled_trade_ids.clear()
        self.acknowledged_order_ids.clear()