"""Fair value estimation and microstructure models."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterator

from src.config import FairValueConfig
from src.market_data.ingestion import RingBuffer
from src.market_data.types import MarketState, OrderBookSnapshot, Side, Trade


@dataclass(slots=True)
class EWMA:
    """Exponentially Weighted Moving Average with slope estimation."""

    alpha: float
    value: Decimal = Decimal("0")
    _prev_value: Decimal = Decimal("0")
    _last_observation: Decimal = Decimal("0")
    _initialized: bool = False

    def update(self, new_value: Decimal) -> Decimal:
        if not self._initialized:
            self.value = new_value
            self._prev_value = new_value
            self._last_observation = new_value
            self._initialized = True
        else:
            self._prev_value = self._last_observation
            self._last_observation = new_value
            self.value = Decimal(str(self.alpha)) * new_value + Decimal(str(1 - self.alpha)) * self.value
        return self.value

    def slope(self) -> Decimal:
        """Estimate slope (value - previous value)."""
        if not self._initialized:
            return Decimal("0")
        return self._last_observation - self._prev_value

    def reset(self) -> None:
        self.value = Decimal("0")
        self._prev_value = Decimal("0")
        self._last_observation = Decimal("0")
        self._initialized = False


@dataclass(slots=True)
class VPINCalculator:
    """Volume-synchronized Probability of Informed Trading."""

    window: int
    volume_per_bucket: Decimal
    buckets: list[dict] = field(default_factory=list)
    current_buy: Decimal = Decimal("0")
    current_sell: Decimal = Decimal("0")
    current_volume: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        if self.volume_per_bucket <= 0:
            raise ValueError("volume_per_bucket must be positive")

    def update(self, fill_side: Side, fill_size: Decimal) -> Decimal:
        """Update with a new fill, return current VPIN."""
        if fill_side == Side.BUY:
            self.current_buy += fill_size
        else:
            self.current_sell += fill_size
        self.current_volume += fill_size

        # Check if bucket is full
        while self.current_volume >= self.volume_per_bucket:
            # Calculate fill ratio for this bucket
            total = self.current_buy + self.current_sell
            if total > 0:
                imbalance = abs(self.current_buy - self.current_sell) / total
            else:
                imbalance = Decimal("0")

            self.buckets.append({
                "buy": self.current_buy,
                "sell": self.current_sell,
                "volume": self.current_volume,
                "imbalance": imbalance,
            })

            # Maintain window
            if len(self.buckets) > self.window:
                self.buckets.pop(0)

            # Reset current bucket (carry over excess volume)
            excess = self.current_volume - self.volume_per_bucket
            self.current_buy = excess * (self.current_buy / self.current_volume) if self.current_volume > 0 else Decimal("0")
            self.current_sell = excess * (self.current_sell / self.current_volume) if self.current_volume > 0 else Decimal("0")
            self.current_volume = excess

        return self.compute()

    def compute(self) -> Decimal:
        """Compute current VPIN value."""
        if not self.buckets or self.current_volume > 0:
            return Decimal("0")

        vpin_sum = sum(b["imbalance"] for b in self.buckets)
        return vpin_sum / Decimal(str(len(self.buckets)))

    def reset(self) -> None:
        self.buckets.clear()
        self.current_buy = Decimal("0")
        self.current_sell = Decimal("0")
        self.current_volume = Decimal("0")


@dataclass(slots=True)
class FillAsymmetryTracker:
    """Tracks fill rate asymmetry to detect adverse selection."""

    window: int
    buy_fills: RingBuffer | None = None
    sell_fills: RingBuffer | None = None

    def __post_init__(self) -> None:
        self.buy_fills = RingBuffer(self.window)
        self.sell_fills = RingBuffer(self.window)

    def record(self, side: Side, fill_price: Decimal, mid_price: Decimal) -> None:
        """Record a fill and whether it was favorable."""
        # A fill is "adverse" if price moved against us after fill
        # For BUY fills: adverse if price drops after (we bought high)
        # For SELL fills: adverse if price rises after (we sold low)
        # We approximate by comparing fill price to mid price at fill time
        if side == Side.BUY:
            # Adverse if we paid more than mid (negative edge)
            edge = mid_price - fill_price
            self.buy_fills.push(edge)
        else:
            # Adverse if we received less than mid (negative edge)
            edge = fill_price - mid_price
            self.sell_fills.push(edge)

    def compute(self) -> Decimal:
        """Compute asymmetry metric: max(buy_adverse_rate, sell_adverse_rate)."""
        buy_adverse = sum(1 for e in self.buy_fills if e < 0) / max(1, len(self.buy_fills))
        sell_adverse = sum(1 for e in self.sell_fills if e < 0) / max(1, len(self.sell_fills))
        return Decimal(str(max(buy_adverse, sell_adverse)))

    def reset(self) -> None:
        self.buy_fills.clear()
        self.sell_fills.clear()


@dataclass(slots=True)
class FairValueEstimator:
    """Estimates fair value from market microstructure."""

    config: FairValueConfig
    ewma_mid: EWMA = field(init=False)
    ewma_spread: EWMA = field(init=False)
    ofi_buffer: RingBuffer = field(init=False)
    vpin_calculator: VPINCalculator = field(init=False)
    asymmetry_tracker: FillAsymmetryTracker = field(init=False)
    position_quantity: Decimal = field(default=Decimal("0"), init=False)

    def __post_init__(self) -> None:
        self.ewma_mid = EWMA(self.config.ewma_alpha)
        self.ewma_spread = EWMA(self.config.ewma_spread_alpha)
        self.ofi_buffer = RingBuffer(self.config.ofi_window)
        self.vpin_calculator = VPINCalculator(
            window=self.config.vpin_window,
            volume_per_bucket=Decimal("1000"),  # Will be calibrated
        )
        self.asymmetry_tracker = FillAsymmetryTracker(self.config.asymmetry_window)

    def update_position(self, quantity: Decimal) -> None:
        """Update current position for inventory skew."""
        self.position_quantity = quantity

    def update(self, snapshot: OrderBookSnapshot, trades: list[Trade]) -> MarketState:
        """Update fair value with new market data."""
        # 1. Update mid price EWMA
        mid = snapshot.mid_price or Decimal("0")
        self.ewma_mid.update(mid)

        # 2. Update spread EWMA
        spread = snapshot.spread or Decimal("0")
        self.ewma_spread.update(spread)

        # 3. Compute order flow imbalance from trades
        ofi = self._compute_ofi(trades, snapshot)
        self.ofi_buffer.push(ofi)

        # 4. Compute volume imbalance from book
        volume_imbalance = Decimal("0")
        total_size = snapshot.bid_size + snapshot.ask_size
        if total_size > 0:
            volume_imbalance = (snapshot.bid_size - snapshot.ask_size) / total_size

        # 5. Update VPIN from trades
        vpin = Decimal("0")
        for trade in trades:
            vpin = self.vpin_calculator.update(trade.side, trade.size)

        # 6. Get latest values
        ewma_mid_val = self.ewma_mid.value
        ewma_spread_val = self.ewma_spread.value
        ofi_signal = self._mean_ofi()
        momentum = self.ewma_mid.slope()

        # 7. Compute inventory skew
        inventory_skew = -self.config.kappa * self.position_quantity / Decimal(str(self.config.ofi_window))

        # 8. Fair value = mid + inventory_skew + ofi_signal + momentum
        fair_value = (
            ewma_mid_val
            + self.config.alpha_inventory * inventory_skew
            + self.config.beta_ofi * ofi_signal
            + self.config.gamma_momentum * momentum
        )

        return MarketState(
            symbol=snapshot.symbol,
            mid_price=fair_value,
            spread=ewma_spread_val,
            bid_size=snapshot.bid_size,
            ask_size=snapshot.ask_size,
            volume_imbalance=volume_imbalance,
            volatility_ewma=ewma_spread_val,
            vpin=vpin,
            last_trade_price=trades[-1].price if trades else ewma_mid_val,
            last_trade_side=trades[-1].side if trades else Side.BUY,
            timestamp=snapshot.timestamp,
        )

    def _compute_ofi(self, trades: list[Trade], snapshot: OrderBookSnapshot) -> Decimal:
        """Compute order flow imbalance from trades."""
        if not trades:
            return Decimal("0")

        buy_volume = sum(t.size for t in trades if t.side == Side.BUY)
        sell_volume = sum(t.size for t in trades if t.side == Side.SELL)
        total = buy_volume + sell_volume

        if total == 0:
            return Decimal("0")

        return (buy_volume - sell_volume) / total

    def _mean_ofi(self) -> Decimal:
        """Mean OFI over window."""
        if not self.ofi_buffer.data:
            return Decimal("0")
        return sum(self.ofi_buffer) / Decimal(str(len(self.ofi_buffer)))

    def on_fill(self, fill_side: Side, fill_price: Decimal, mid_price: Decimal) -> None:
        """Process a fill for adverse selection tracking."""
        self.asymmetry_tracker.record(fill_side, fill_price, mid_price)

    def get_asymmetry(self) -> Decimal:
        """Get current fill asymmetry."""
        return self.asymmetry_tracker.compute()

    def get_vpin(self) -> Decimal:
        """Get current VPIN."""
        return self.vpin_calculator.compute()

    def reset(self) -> None:
        """Reset all internal state."""
        self.ewma_mid.reset()
        self.ewma_spread.reset()
        self.ofi_buffer.clear()
        self.vpin_calculator.reset()
        self.asymmetry_tracker.reset()
        self.position_quantity = Decimal("0")