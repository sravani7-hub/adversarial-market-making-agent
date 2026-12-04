"""Tests for VPIN and adverse selection detection."""

import pytest
from decimal import Decimal

from src.market_data.types import Side
from src.pricing.fair_value import VPINCalculator, FillAsymmetryTracker


class TestVPINCalculator:
    """Comprehensive VPIN tests."""

    def test_zero_volume_returns_zero(self):
        vpin = VPINCalculator(window=10, volume_per_bucket=Decimal("100"))
        assert vpin.compute() == Decimal("0")

    def test_pure_buy_flow_max_vpin(self):
        vpin = VPINCalculator(window=10, volume_per_bucket=Decimal("100"))
        for _ in range(10):
            vpin.update(Side.BUY, Decimal("100"))
        # All buckets have 100% buy, imbalance = 1.0
        assert vpin.compute() == Decimal("1")

    def test_pure_sell_flow_max_vpin(self):
        vpin = VPINCalculator(window=10, volume_per_bucket=Decimal("100"))
        for _ in range(10):
            vpin.update(Side.SELL, Decimal("100"))
        assert vpin.compute() == Decimal("1")

    def test_balanced_flow_zero_vpin(self):
        vpin = VPINCalculator(window=10, volume_per_bucket=Decimal("100"))
        for _ in range(10):
            vpin.update(Side.BUY, Decimal("50"))
            vpin.update(Side.SELL, Decimal("50"))
        # Perfectly balanced: imbalance = 0
        assert vpin.compute() == Decimal("0")

    def test_partial_buckets(self):
        vpin = VPINCalculator(window=5, volume_per_bucket=Decimal("100"))
        # Fill 2.5 buckets
        vpin.update(Side.BUY, Decimal("100"))   # bucket 1: 100% buy
        vpin.update(Side.SELL, Decimal("100"))  # bucket 2: 100% sell
        vpin.update(Side.BUY, Decimal("50"))    # bucket 3: partial
        # Only 2 complete buckets in window of 5
        assert vpin.compute() == Decimal("0")  # Not enough buckets

    def test_excess_volume_carryover(self):
        vpin = VPINCalculator(window=10, volume_per_bucket=Decimal("100"))
        vpin.update(Side.BUY, Decimal("150"))  # 1 full bucket + 50 carryover
        # First bucket: 100% buy, imbalance = 1
        # Current bucket: 50 buy, 0 sell
        assert len(vpin.buckets) == 1
        assert vpin.current_volume == Decimal("50")

    def test_window_sliding(self):
        vpin = VPINCalculator(window=3, volume_per_bucket=Decimal("100"))
        # Fill 5 buckets
        for i in range(5):
            vpin.update(Side.BUY, Decimal("100"))
        # Window=3, so only last 3 buckets count
        assert len(vpin.buckets) == 3
        assert vpin.compute() == Decimal("1")


class TestFillAsymmetryTracker:
    """Tests for fill asymmetry tracking."""

    def test_initialization(self):
        tracker = FillAsymmetryTracker(window=10)
        assert tracker.compute() == Decimal("0")

    def test_adverse_buy_fills(self):
        tracker = FillAsymmetryTracker(window=10)
        # Buy fills above mid = adverse
        for _ in range(5):
            tracker.record(Side.BUY, Decimal("100.05"), Decimal("100.00"))
        assert tracker.compute() == Decimal("1.0")  # 100% adverse

    def test_favorable_buy_fills(self):
        tracker = FillAsymmetryTracker(window=10)
        # Buy fills below mid = favorable
        for _ in range(5):
            tracker.record(Side.BUY, Decimal("99.95"), Decimal("100.00"))
        assert tracker.compute() == Decimal("0")  # 0% adverse

    def test_mixed_fills(self):
        tracker = FillAsymmetryTracker(window=10)
        # 3 adverse, 2 favorable buys
        for _ in range(3):
            tracker.record(Side.BUY, Decimal("100.05"), Decimal("100.00"))
        for _ in range(2):
            tracker.record(Side.BUY, Decimal("99.95"), Decimal("100.00"))
        assert tracker.compute() == Decimal("0.6")  # 60% adverse

    def test_sell_side_asymmetry(self):
        tracker = FillAsymmetryTracker(window=10)
        # Sell fills below mid = adverse
        for _ in range(4):
            tracker.record(Side.SELL, Decimal("99.95"), Decimal("100.00"))
        # 1 favorable sell
        tracker.record(Side.SELL, Decimal("100.05"), Decimal("100.00"))
        assert tracker.compute() == Decimal("0.8")  # 80% adverse

    def test_max_of_both_sides(self):
        tracker = FillAsymmetryTracker(window=10)
        # Buy side: 50% adverse
        for _ in range(5):
            tracker.record(Side.BUY, Decimal("100.05"), Decimal("100.00"))
        for _ in range(5):
            tracker.record(Side.BUY, Decimal("99.95"), Decimal("100.00"))
        # Sell side: 80% adverse
        for _ in range(8):
            tracker.record(Side.SELL, Decimal("99.95"), Decimal("100.00"))
        for _ in range(2):
            tracker.record(Side.SELL, Decimal("100.05"), Decimal("100.00"))
        # Should return max(0.5, 0.8) = 0.8
        assert tracker.compute() == Decimal("0.8")

    def test_window_limiting(self):
        tracker = FillAsymmetryTracker(window=3)
        # Record 5 fills, only last 3 should count
        tracker.record(Side.BUY, Decimal("100.05"), Decimal("100.00"))  # adverse
        tracker.record(Side.BUY, Decimal("100.05"), Decimal("100.00"))  # adverse
        tracker.record(Side.BUY, Decimal("99.95"), Decimal("100.00"))   # favorable
        tracker.record(Side.BUY, Decimal("99.95"), Decimal("100.00"))   # favorable
        tracker.record(Side.BUY, Decimal("99.95"), Decimal("100.00"))   # favorable
        # Last 3: 0 adverse, 3 favorable -> 0%
        assert tracker.compute() == Decimal("0")