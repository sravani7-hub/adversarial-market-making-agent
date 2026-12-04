# Problem 3 – Adversarial Market-Making Agent

**Candidate:** Add your name before final submission  
**Institution / Roll Number:** Add your details before final submission  
**Repository:** https://github.com/sravani7-hub/adversarial-market-making-agent

## 1. Problem definition

The project implements a simulated market-making agent that maintains two-sided quotes while managing inventory and exposure to adverse selection. The objective is to demonstrate a modular quoting, execution, and risk-control workflow in a deterministic test environment; simulated results do not imply guaranteed profitability.

## 2. Solution overview

The agent runs as a command-line Python process. On each market-data tick it updates fair value, evaluates adverse-selection indicators, generates quotes, validates them against risk limits, and submits or cancels orders through a simulated exchange.

The main processing flow is:

1. Ingest an order-book snapshot and recent trades.
2. Update EWMA mid-price/spread, order-flow imbalance, momentum, and VPIN.
3. Update fill-asymmetry measurements when fills occur.
4. Generate bid and ask quotes with spread floors, inventory skew, and tick rounding.
5. Validate position, loss, and quote-size constraints.
6. Submit orders, process acknowledgements/fills, and cancel stale quotes.

## 3. Architecture

- **Market data:** typed book, trade, position, quote, and fill structures; synthetic market feed and ring buffers.
- **Pricing:** fair-value estimator using EWMA, order-flow imbalance, inventory skew, and momentum; VPIN and fill-asymmetry trackers.
- **Strategy:** quote engine and adverse-selection guard. The guard can widen spreads, skew one side, or recommend pulling quotes during cooldown.
- **Risk:** position/loss checks, quote freshness, fill-ID deduplication, and active-order tracking.
- **Execution:** order lifecycle management and a simulated exchange with price-time-priority matching and seeded randomness.

## 4. Risk controls and edge cases

The configured defaults include a 5,000-unit maximum position with a 90% effective buffer and a daily-loss limit of 10,000 with a 90% effective buffer. The risk manager checks projected position before quote placement, detects duplicate fill IDs, and exposes invariant checks for position, loss, and active client-order IDs. Stale quotes are identified during refresh and sent through the cancellation path.

The tests cover position updates and flips, loss/position checks, stale quotes, quote crossing prevention, VPIN bucket carryover, adverse-fill tracking, deterministic seeds, and end-to-end simulation behavior.

## 5. Verification

The repository test suite was run locally with:

```bash
python -m pytest -q
```

**Result: 96 passed.** A one-second command-line smoke test also completed successfully. These results verify the included tests and basic runtime path only. A formal performance benchmark, live-exchange validation, and profitability study have not been performed and are not claimed here.

## 6. Reproduction and deployment

Run `docker build -t amm . && docker run --rm amm` from the repository root. Runtime dependencies are pinned in requirements.lock and direct dependencies in pyproject.toml. CI checks the test suite and container execution. The three-minute target requires a measured build and run on the evaluation host.

## 7. Quantitative evaluation

The simulator exposes realized and unrealized PnL, position, fill count, VPIN and spread multiplier. Compare these across held-out seeds and adverse-flow probabilities, including stressed scenarios. Report invariant violations and negative outcomes rather than excluding them. No independent opposing-agent or out-of-sample dataset results are available.

## 8. Trade-offs and limitations

The implementation favors a readable, single-process Python architecture and deterministic simulation over production-grade latency. The order book, market feed, and fill model are simplified; real deployment would require exchange connectivity, persistence, observability, robust recovery, market-impact modeling, and independent risk validation. The project is for simulation and educational use, not live trading advice or a guarantee of returns.
