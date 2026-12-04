"""Execution engine - manages order lifecycle and exchange interaction."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from src.config import AgentConfig
from src.market_data.types import (
    CancelAck,
    Fill,
    Order,
    OrderAck,
    OrderBookSnapshot,
    OrderStatus,
    OrderType,
    Quote,
    Side,
    TimeInForce,
)
from src.execution.exchange import SimulatedExchange
from src.risk.manager import RiskManager, RiskDecision, RiskCheckResult
from src.strategy.quote_engine import QuoteEngine, GuardDecision, GuardAction


@dataclass(slots=True)
class ExecutionEngine:
    """Manages order lifecycle: placement, tracking, cancellation."""

    config: AgentConfig
    exchange: SimulatedExchange
    risk_manager: RiskManager
    quote_engine: QuoteEngine
    position: any  # Position type
    fair_value_estimator: any  # FairValueEstimator

    # State
    next_order_id: int = 0
    next_client_order_id: int = 0
    pending_orders: dict[str, Order] = field(default_factory=dict)
    last_quote_refresh_ns: int = 0
    quotes_outstanding: bool = False

    def generate_order_id(self) -> str:
        self.next_order_id += 1
        return f"ORD_{self.next_order_id:08d}"

    def generate_client_order_id(self) -> str:
        self.next_client_order_id += 1
        return f"CL_{self.next_client_order_id:08d}"

    def refresh_quotes(self, market_state: any, now_ns: int) -> list[Order]:
        """Generate and place new quotes, cancelling old ones."""
        orders_to_send = []

        # 1. Cancel stale quotes
        stale_order_ids = [q.order_id for q in self.risk_manager.get_active_quotes()]
        # Cancel old quotes synchronously before reserving replacement exposure.
        self.cancel_orders(stale_order_ids, now_ns)
        stale_order_ids = []
        for oid in stale_order_ids:
            cancel_order = Order(
                order_id=oid,
                client_order_id="",
                symbol=self.config.agent.symbol,
                side=Side.BUY,  # Side doesn't matter for cancel
                price=Decimal("0.01"),
                size=Decimal("0"),
                order_type=OrderType.LIMIT,
                time_in_force=TimeInForce.IOC,
                timestamp=now_ns,
            )
            orders_to_send.append(cancel_order)

        # 2. Cancel all quotes if risk limits breached
        if self.risk_manager.should_pull_all_quotes(self.position):
            for quote in self.risk_manager.get_active_quotes():
                if quote.is_active:
                    cancel_order = Order(
                        order_id=quote.order_id,
                        client_order_id="",
                        symbol=self.config.agent.symbol,
                        side=Side.BUY,
                        price=Decimal("0.01"),
                        size=Decimal("0"),
                        order_type=OrderType.LIMIT,
                        time_in_force=TimeInForce.IOC,
                        timestamp=now_ns,
                    )
                    orders_to_send.append(cancel_order)

        # 3. Generate new quotes if not pulling all
        if not self.risk_manager.should_pull_all_quotes(self.position):
            self.next_client_order_id += 1
            bid_quote, ask_quote = self.quote_engine.generate_quotes(
                market_state,
                self.position.quantity,
                self.next_client_order_id,
            )

            # Assign order IDs
            bid_quote.order_id = self.generate_order_id()
            ask_quote.order_id = self.generate_order_id()

            # Risk check
            bid_check = self.risk_manager.can_place_quote(bid_quote, self.position)
            ask_check = self.risk_manager.can_place_quote(ask_quote, self.position)

            if bid_check.result == RiskCheckResult.ALLOW:
                bid_order = self._quote_to_order(bid_quote, now_ns)
                orders_to_send.append(bid_order)
                self.risk_manager.register_active_quote(bid_quote)

            if ask_check.result == RiskCheckResult.ALLOW:
                ask_order = self._quote_to_order(ask_quote, now_ns)
                orders_to_send.append(ask_order)
                self.risk_manager.register_active_quote(ask_quote)

        self.last_quote_refresh_ns = now_ns
        self.quotes_outstanding = len(orders_to_send) > 0

        return orders_to_send

    def _quote_to_order(self, quote: Quote, timestamp: int) -> Order:
        """Convert quote to order."""
        return Order(
            order_id=quote.order_id,
            client_order_id=quote.client_order_id,
            symbol=self.config.agent.symbol,
            side=quote.side,
            price=quote.price,
            size=quote.size,
            order_type=OrderType.LIMIT,
            time_in_force=TimeInForce.GTC,
            timestamp=timestamp,
        )

    def process_ack(self, ack: OrderAck) -> None:
        """Process order acknowledgment."""
        self.risk_manager.on_order_ack(ack)
        if ack.status == OrderStatus.REJECTED:
            self.risk_manager.unregister_quote(ack.order_id)

        # Remove from pending
        self.pending_orders.pop(ack.client_order_id, None)

    def process_cancel_ack(self, ack: CancelAck) -> None:
        """Process cancel acknowledgment."""
        self.risk_manager.on_cancel_ack(ack)

    def process_fill(self, fill: Fill) -> None:
        """Process fill - update position and risk."""
        self.risk_manager.on_fill(fill, self.position)

        # Update fair value estimator for adverse selection tracking
        # We need market state for mid price - approximate from fill
        mid_approx = fill.price  # Simplified
        self.fair_value_estimator.on_fill(fill.side, fill.price, mid_approx)

        # Check adverse selection
        # We need market state - would be passed in real implementation
        # guard_decision = self.quote_engine.adverse_selection_guard.on_fill(...)
        # self.quote_engine.apply_guard_decision(guard_decision)

    def submit_orders(self, orders: list[Order]) -> list[OrderAck]:
        """Submit orders to exchange and return acknowledgments."""
        acks = []
        for order in orders:
            if order.size == 0:
                cancel_ack = self.exchange.cancel_order(order.order_id, order.timestamp)
                self.process_cancel_ack(cancel_ack)
                continue
            if self.risk_manager.should_pull_all_quotes(self.position):
                self.risk_manager.unregister_quote(order.order_id)
                continue
            self.pending_orders[order.client_order_id] = order
            ack = self.exchange.submit_order(order)
            acks.append(ack)
            self.process_ack(ack)
            for fill in ack.fills:
                self.process_fill(fill)
        return acks

    def cancel_orders(self, order_ids: list[str], timestamp: int) -> list[CancelAck]:
        """Cancel orders."""
        acks = []
        for oid in order_ids:
            ack = self.exchange.cancel_order(oid, timestamp)
            acks.append(ack)
            self.process_cancel_ack(ack)
        return acks

    def should_refresh_quotes(self, now_ns: int) -> bool:
        """Check if quotes should be refreshed."""
        interval_ns = self.config.market_making.quote_refresh_ms * 1_000_000
        return (now_ns - self.last_quote_refresh_ns) >= interval_ns

    def get_metrics(self) -> dict:
        """Get execution metrics."""
        active = self.risk_manager.get_active_quotes()
        return {
            "active_quotes": len(active),
            "pending_orders": len(self.pending_orders),
            "total_fills": len(self.risk_manager.filled_trade_ids),
            "position": float(self.position.quantity),
            "realized_pnl": float(self.position.realized_pnl),
            "unrealized_pnl": float(self.position.unrealized_pnl),
        }