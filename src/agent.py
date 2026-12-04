"""Main agent entry point - Adversarial Market-Making Agent."""

from __future__ import annotations

import argparse
import logging
import sys
from decimal import Decimal
from pathlib import Path

from src.config import AgentConfig, load_config
from src.market_data.ingestion import MarketDataFeed
from src.market_data.types import OrderBookSnapshot, Position, Side, Trade
from src.pricing.fair_value import FairValueEstimator
from src.risk.manager import RiskManager
from src.strategy.quote_engine import QuoteEngine, AdverseSelectionGuard
from src.execution.engine import ExecutionEngine
from src.execution.exchange import SimulatedExchange


def setup_logging(level: str) -> None:
    """Configure logging."""
    logging.basicConfig(
        level=getattr(logging, level.upper()),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def run_simulation(config: AgentConfig) -> dict:
    """Run the market-making simulation."""
    logger = logging.getLogger("market_making_agent")

    # Initialize components
    config.exchange.seed = config.agent.seed
    exchange = SimulatedExchange(config.exchange)
    market_feed = MarketDataFeed(
        symbol=config.agent.symbol,
        initial_mid=Decimal("100.00"),
        tick_size=config.exchange.tick_size,
        volatility=Decimal("0.0005"),
        seed=config.agent.seed,
    )

    position = Position(symbol=config.agent.symbol)

    fair_value_estimator = FairValueEstimator(config.fair_value)
    risk_manager = RiskManager(config)
    adverse_guard = AdverseSelectionGuard(config.adverse_selection, fair_value_estimator)
    quote_engine = QuoteEngine(config.market_making, fair_value_estimator, adverse_guard)

    execution_engine = ExecutionEngine(
        config=config,
        exchange=exchange,
        risk_manager=risk_manager,
        quote_engine=quote_engine,
        position=position,
        fair_value_estimator=fair_value_estimator,
    )

    # Simulation loop
    start_time_ns = 1_000_000_000_000  # Logical simulation clock for reproducibility
    run_duration_ns = config.agent.run_duration_seconds * 1_000_000_000
    current_ns = start_time_ns
    tick_interval_ns = 100_000_000  # 100ms per tick

    logger.info(f"Starting simulation for {config.agent.run_duration_seconds}s")
    logger.info(f"Symbol: {config.agent.symbol}, Seed: {config.agent.seed}")

    tick_count = 0
    fill_count = 0

    while current_ns - start_time_ns < run_duration_ns:
        # 1. Get market data
        snapshot, trades = market_feed.next_tick(current_ns)

        # 2. Update fair value
        market_state = fair_value_estimator.update(snapshot, trades)

        # 3. Refresh quotes if needed
        if execution_engine.should_refresh_quotes(current_ns):
            orders = execution_engine.refresh_quotes(market_state, current_ns)
            if orders:
                acks = execution_engine.submit_orders(orders)
                fill_count += sum(len(ack.fills) for ack in acks)

        # 4. Simulate adverse selection fills on our quotes
        active_quotes = risk_manager.get_active_quotes()
        for quote in active_quotes:
            adv_fill = exchange.simulate_adverse_fill(
                quote.side, quote.price, quote.size, current_ns
            )
            if adv_fill:
                execution_engine.process_fill(adv_fill)
                fill_count += 1

        # 5. Update adverse selection guard cooldown
        elapsed_ms = (current_ns - start_time_ns) // 1_000_000
        adverse_guard.update_cooldown(elapsed_ms)

        # 6. Update position unrealized PnL
        if position.quantity != 0 and market_state.mid_price > 0:
            if position.quantity > 0:
                position.unrealized_pnl = (market_state.mid_price - position.avg_entry_price) * position.quantity
            else:
                position.unrealized_pnl = (position.avg_entry_price - market_state.mid_price) * -position.quantity

        # Progress logging
        tick_count += 1
        if tick_count % 50 == 0:
            metrics = execution_engine.get_metrics()
            logger.info(
                f"Tick {tick_count} | Pos: {metrics['position']:.0f} | "
                f"Realized: ${metrics['realized_pnl']:.2f} | "
                f"Unrealized: ${metrics['unrealized_pnl']:.2f} | "
                f"Fills: {fill_count} | "
                f"VPIN: {fair_value_estimator.get_vpin():.3f} | "
                f"Asym: {fair_value_estimator.get_asymmetry():.3f}"
            )

        current_ns += tick_interval_ns

    # Final metrics
    final_metrics = execution_engine.get_metrics()
    final_metrics.update({
        "total_ticks": tick_count,
        "total_fills": fill_count,
        "final_vpin": float(fair_value_estimator.get_vpin()),
        "final_asymmetry": float(fair_value_estimator.get_asymmetry()),
        "spread_multiplier": quote_engine.spread_multiplier,
    })

    logger.info("Simulation complete")
    logger.info(f"Final PnL: ${final_metrics['realized_pnl'] + final_metrics['unrealized_pnl']:.2f}")
    logger.info(f"Total Fills: {fill_count}")

    # Check invariants
    violations = risk_manager.check_invariants(position)
    if violations:
        logger.error(f"INVARIANT VIOLATIONS: {violations}")
    else:
        logger.info("All invariants satisfied ✓")

    return final_metrics


def main() -> int:
    parser = argparse.ArgumentParser(description="Adversarial Market-Making Agent")
    parser.add_argument("--config", type=str, default="config.yaml", help="Config file path")
    parser.add_argument("--seed", type=int, help="Random seed override")
    parser.add_argument("--duration", type=int, help="Run duration in seconds")
    parser.add_argument("--log-level", type=str, default="INFO", help="Log level")
    args = parser.parse_args()

    setup_logging(args.log_level)
    logger = logging.getLogger("market_making_agent")

    try:
        config = load_config(args.config)
        if args.seed is not None:
            config.agent.seed = args.seed
        if args.duration is not None:
            config.agent.run_duration_seconds = args.duration

        logger.info(f"Loaded config: {config.agent.symbol}, seed={config.agent.seed}")

        metrics = run_simulation(config)

        # Print summary
        print("\n" + "=" * 60)
        print("SIMULATION SUMMARY")
        print("=" * 60)
        print(f"Symbol:           {config.agent.symbol}")
        print(f"Duration:         {config.agent.run_duration_seconds}s")
        print(f"Seed:             {config.agent.seed}")
        print(f"Total Ticks:      {metrics['total_ticks']}")
        print(f"Total Fills:      {metrics['total_fills']}")
        print(f"Final Position:   {metrics['position']:.0f}")
        print(f"Realized PnL:     ${metrics['realized_pnl']:.2f}")
        print(f"Unrealized PnL:   ${metrics['unrealized_pnl']:.2f}")
        print(f"Total PnL:        ${metrics['realized_pnl'] + metrics['unrealized_pnl']:.2f}")
        print(f"Final VPIN:       {metrics['final_vpin']:.4f}")
        print(f"Final Asymmetry:  {metrics['final_asymmetry']:.4f}")
        print(f"Spread Mult:      {metrics['spread_multiplier']:.2f}x")
        print("=" * 60)

        return 0

    except Exception as e:
        logger.exception("Simulation failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())