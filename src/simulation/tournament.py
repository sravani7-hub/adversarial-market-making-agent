"""Local price-sensitive opponent evaluation using the existing trading engine."""
from decimal import Decimal
from src.config import load_config
from src.execution.engine import ExecutionEngine
from src.execution.exchange import SimulatedExchange
from src.market_data.ingestion import MarketDataFeed
from src.market_data.types import Fill, Position
from src.pricing.fair_value import FairValueEstimator
from src.risk.manager import RiskManager
from src.strategy.quote_engine import QuoteEngine, AdverseSelectionGuard, GuardDecision, GuardAction
from src.simulation.opponents import OpponentFlow


def run_tournament(config):
    cfg = config.model_copy(deep=True)
    flow = OpponentFlow(cfg.agent.seed, cfg.exchange.adverse_selection_probability)
    cfg.exchange.fill_probability = 0
    cfg.exchange.seed = cfg.agent.seed
    exchange = SimulatedExchange(cfg.exchange)
    feed = MarketDataFeed(cfg.agent.symbol, Decimal("100"), cfg.exchange.tick_size,
                          volatility=Decimal("0.05"), seed=cfg.agent.seed)
    position = Position(symbol=cfg.agent.symbol)
    estimator = FairValueEstimator(cfg.fair_value)
    risk = RiskManager(cfg)
    guard = AdverseSelectionGuard(cfg.adverse_selection, estimator)
    quotes = QuoteEngine(cfg.market_making, estimator, guard)
    engine = ExecutionEngine(cfg, exchange, risk, quotes, position, estimator)
    start, step = 1_000_000_000_000, 100_000_000
    snapshot, trades = feed.next_tick(start)
    previous = Decimal("100")
    counts = dict(noise=0, momentum=0, informed=0)
    peak = Decimal("0")
    drawdown = Decimal("0")
    violations = set()
    for i in range(cfg.agent.run_duration_seconds * 10):
        now = start + i * step
        state = estimator.update(snapshot, trades)
        mid = state.mid_price
        # The opponent alone receives the next latent fundamental price.
        next_snapshot, next_trades = feed.next_tick(now + step)
        future = feed._mid
        position.unrealized_pnl = (mid - position.avg_entry_price) * position.quantity
        engine.cancel_orders(risk.check_quote_freshness(now), now)
        if risk.should_pull_all_quotes(position) or guard.in_cooldown:
            engine.cancel_orders([q.order_id for q in risk.get_active_quotes()], now)
        elif engine.should_refresh_quotes(now):
            engine.submit_orders(engine.refresh_quotes(state, now))
        active = [q for q in risk.get_active_quotes() if q.order_id in exchange.book.order_index]
        if not risk.should_pull_all_quotes(position) and not guard.in_cooldown:
            kind, quote, size = flow.select(active, mid, previous, future, cfg.exchange.tick_size)
            if quote is not None:
                fill = Fill(fill_id=f"OPP_{i}", order_id=quote.order_id,
                            client_order_id=quote.client_order_id, symbol=cfg.agent.symbol,
                            side=quote.side, price=quote.price, size=size,
                            timestamp=now, liquidity_flag="M")
                engine.process_fill(fill)
                engine.cancel_orders([quote.order_id], now)
                counts[kind] += 1
                quotes.apply_guard_decision(guard.on_fill(fill.side, fill.price, state))
        was_cooling = guard.in_cooldown
        guard.update_cooldown(100)
        if was_cooling and not guard.in_cooldown:
            quotes.apply_guard_decision(GuardDecision(GuardAction.NORMAL))
        position.unrealized_pnl = (mid - position.avg_entry_price) * position.quantity
        pnl = position.realized_pnl + position.unrealized_pnl
        peak = max(peak, pnl)
        drawdown = max(drawdown, peak - pnl)
        if risk.should_pull_all_quotes(position) or guard.in_cooldown:
            engine.cancel_orders([q.order_id for q in risk.get_active_quotes()], now)
        violations.update(risk.check_invariants(position))
        previous = mid
        snapshot, trades = next_snapshot, next_trades
    engine.cancel_orders([q.order_id for q in risk.get_active_quotes()], start + cfg.agent.run_duration_seconds * 1_000_000_000)
    metrics = engine.get_metrics()
    metrics.update(opponents=counts, max_drawdown=float(drawdown),
                   invariant_violations=sorted(violations), risk_halted=risk.halted)
    return metrics
