"""Quote generation engine and adverse selection protection."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from src.config import AdverseSelectionConfig, MarketMakingConfig
from src.market_data.types import MarketState, Quote, Side
from src.pricing.fair_value import FairValueEstimator


class GuardAction(Enum):
    """Actions recommended by adverse selection guard."""
    NORMAL = "NORMAL"
    WIDEN_SPREADS = "WIDEN_SPREADS"
    SKEW_QUOTES = "SKEW_QUOTES"
    PULL_ALL_QUOTES = "PULL_ALL_QUOTES"


@dataclass(frozen=True, slots=True)
class GuardDecision:
    """Decision from adverse selection guard."""
    action: GuardAction
    spread_multiplier: float = 1.0
    bid_pull_bps: int = 0
    ask_pull_bps: int = 0
    cooldown_ms: int = 0
    reason: str = ""


@dataclass(slots=True)
class AdverseSelectionGuard:
    """Detects toxic order flow and recommends defensive actions."""

    config: AdverseSelectionConfig
    fair_value_estimator: FairValueEstimator
    toxic_fill_count: int = 0
    in_cooldown: bool = False
    cooldown_remaining_ms: int = 0

    def on_fill(self, fill_side: Side, fill_price: Decimal, market_state: MarketState) -> GuardDecision:
        """Process a fill and return recommended action."""
        # Update adverse selection metrics in fair value estimator
        self.fair_value_estimator.on_fill(fill_side, fill_price, market_state.mid_price)

        # Check cooldown
        if self.in_cooldown:
            return GuardDecision(
                action=GuardAction.PULL_ALL_QUOTES,
                cooldown_ms=self.cooldown_remaining_ms,
                reason="In cooldown period after toxic fills",
            )

        # Get current metrics
        vpin = self.fair_value_estimator.get_vpin()
        asymmetry = self.fair_value_estimator.get_asymmetry()

        # Decision logic
        # 1. VPIN threshold - widen spreads
        if vpin > self.config.vpin_threshold:
            self.toxic_fill_count += 1
            return GuardDecision(
                action=GuardAction.WIDEN_SPREADS,
                spread_multiplier=self.config.vpin_widen_multiplier,
                reason=f"VPIN {vpin:.3f} exceeds threshold {self.config.vpin_threshold}",
            )

        # 2. Fill asymmetry - skew quotes away from toxic side
        if asymmetry > self.config.asymmetry_threshold:
            self.toxic_fill_count += 1
            if fill_side == Side.BUY:
                # We got lifted on bid - pull bid, push ask
                return GuardDecision(
                    action=GuardAction.SKEW_QUOTES,
                    bid_pull_bps=5,
                    reason=f"Buy-side asymmetry {asymmetry:.3f} exceeds threshold",
                )
            else:
                # We got hit on ask - pull ask, push bid
                return GuardDecision(
                    action=GuardAction.SKEW_QUOTES,
                    ask_pull_bps=5,
                    reason=f"Sell-side asymmetry {asymmetry:.3f} exceeds threshold",
                )

        # 3. Too many toxic fills - pull all quotes
        if self.toxic_fill_count >= self.config.max_toxic_fills:
            self.in_cooldown = True
            self.cooldown_remaining_ms = self.config.toxic_cooldown_ms
            return GuardDecision(
                action=GuardAction.PULL_ALL_QUOTES,
                cooldown_ms=self.config.toxic_cooldown_ms,
                reason=f"Max toxic fills ({self.config.max_toxic_fills}) reached",
            )

        # Normal operation - decay toxic fill count
        if self.toxic_fill_count > 0:
            self.toxic_fill_count = max(0, self.toxic_fill_count - 1)

        return GuardDecision(action=GuardAction.NORMAL)

    def update_cooldown(self, elapsed_ms: int) -> None:
        """Update cooldown timer."""
        if self.in_cooldown:
            self.cooldown_remaining_ms = max(0, self.cooldown_remaining_ms - elapsed_ms)
            if self.cooldown_remaining_ms == 0:
                self.in_cooldown = False
                self.toxic_fill_count = 0


@dataclass(slots=True)
class QuoteEngine:
    """Generates bid/ask quotes based on fair value and risk parameters."""

    config: MarketMakingConfig
    fair_value_estimator: FairValueEstimator
    adverse_selection_guard: AdverseSelectionGuard
    spread_multiplier: float = 1.0
    bid_pull_bps: int = 0
    ask_pull_bps: int = 0

    def generate_quotes(
        self,
        market_state: MarketState,
        position_quantity: Decimal,
        next_client_order_id: int,
    ) -> tuple[Quote, Quote]:
        """Generate bid and ask quotes."""
        # Update fair value estimator with current position
        self.fair_value_estimator.update_position(position_quantity)

        fv = market_state.mid_price
        base_spread = market_state.spread

        # Apply spread multiplier from adverse selection guard
        effective_spread = base_spread * Decimal(str(self.spread_multiplier))

        # Minimum spread floor
        min_spread = (
            Decimal(str(self.config.base_spread_bps))
            / Decimal("10000") * fv * Decimal(str(self.spread_multiplier))
        )
        if effective_spread < min_spread:
            effective_spread = min_spread

        half_spread = effective_spread / 2

        # Inventory adjustment
        inventory_ratio = position_quantity / Decimal(str(self.config.target_position))
        inventory_adjustment = Decimal(str(self.config.kappa)) * inventory_ratio * half_spread

        # Calculate raw prices
        bid_price = fv - half_spread - inventory_adjustment
        ask_price = fv + half_spread - inventory_adjustment

        # Apply adverse selection skewing
        if self.bid_pull_bps > 0:
            bid_price -= fv * Decimal(str(self.bid_pull_bps)) / Decimal("10000")
        if self.ask_pull_bps > 0:
            ask_price += fv * Decimal(str(self.ask_pull_bps)) / Decimal("10000")

        # Round to tick size
        tick_size = Decimal("0.01")  # Should come from exchange config
        bid_price = self._round_to_tick(bid_price, tick_size, round_down=True)
        ask_price = self._round_to_tick(ask_price, tick_size, round_down=False)

        # Ensure bid < ask
        if bid_price >= ask_price:
            bid_price = ask_price - tick_size

        # Quote size - scale with inventory
        base_size = Decimal(str(self.config.max_quote_size))
        if position_quantity > 0:
            # Long position - reduce bid size, increase ask size
            bid_size = base_size * Decimal("0.5")
            ask_size = base_size
        elif position_quantity < 0:
            # Short position - increase bid size, reduce ask size
            bid_size = base_size
            ask_size = base_size * Decimal("0.5")
        else:
            bid_size = base_size
            ask_size = base_size

        # Clamp to min/max
        bid_size = max(self.config.min_quote_size, min(self.config.max_quote_size, int(bid_size)))
        ask_size = max(self.config.min_quote_size, min(self.config.max_quote_size, int(ask_size)))

        # Create quotes
        bid_quote = Quote(
            order_id="",  # Will be set by execution engine
            client_order_id=f"BID_{next_client_order_id}",
            side=Side.BUY,
            price=bid_price,
            size=bid_size,
            timestamp=market_state.timestamp,
        )

        ask_quote = Quote(
            order_id="",
            client_order_id=f"ASK_{next_client_order_id}",
            side=Side.SELL,
            price=ask_price,
            size=ask_size,
            timestamp=market_state.timestamp,
        )

        return bid_quote, ask_quote

    def apply_guard_decision(self, decision: GuardDecision) -> None:
        """Apply a guard decision to quote parameters."""
        if decision.action == GuardAction.WIDEN_SPREADS:
            self.spread_multiplier = decision.spread_multiplier
        elif decision.action == GuardAction.SKEW_QUOTES:
            self.bid_pull_bps = decision.bid_pull_bps
            self.ask_pull_bps = decision.ask_pull_bps
        elif decision.action == GuardAction.PULL_ALL_QUOTES:
            self.spread_multiplier = 100.0  # Effectively pulls quotes
        elif decision.action == GuardAction.NORMAL:
            self.spread_multiplier = 1.0
            self.bid_pull_bps = 0
            self.ask_pull_bps = 0

    def _round_to_tick(self, price: Decimal, tick_size: Decimal, round_down: bool) -> Decimal:
        """Round price to nearest tick."""
        if tick_size == 0:
            return price
        ticks = price / tick_size
        if round_down:
            rounded_ticks = ticks.to_integral_value(rounding="ROUND_FLOOR")
        else:
            rounded_ticks = ticks.to_integral_value(rounding="ROUND_CEILING")
        return rounded_ticks * tick_size