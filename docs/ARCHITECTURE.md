# Architecture – Adversarial Market-Making Agent

## Component flow

```text
Synthetic Market Feed
        |
        v
Order-book Snapshot + Trades
        |
        v
Fair-Value Estimator <---- Position
        |  EWMA / OFI / momentum / inventory skew
        v
Adverse-Selection Guard <---- VPIN / fill asymmetry
        |
        v
Quote Engine
        |  Bid / ask, spread floor, tick rounding
        v
Risk Manager
        |  Position / loss / size / freshness checks
        v
Execution Engine
        |
        v
Simulated Exchange
        |  Matching / fills / latency / cancellations
        +----------------------> Position and PnL updates
```

## Modules

| Module | Responsibility |
|---|---|
| `src/market_data/types.py` | Domain types for levels, snapshots, trades, orders, quotes, fills, and positions |
| `src/market_data/ingestion.py` | Synthetic market feed, order-book snapshots, and fixed-capacity ring buffer |
| `src/pricing/fair_value.py` | EWMA, fair-value signals, VPIN buckets, and fill asymmetry |
| `src/strategy/quote_engine.py` | Bid/ask generation and adverse-selection response decisions |
| `src/risk/manager.py` | Position/loss checks, duplicate-fill protection, and quote lifecycle tracking |
| `src/execution/engine.py` | Quote refresh, order submission, fill processing, and stale-order cancellation |
| `src/execution/exchange.py` | Simulated matching engine, latency, and configurable fill behavior |
| `src/config.py` | Pydantic configuration models and YAML loading |
| `src/agent.py` | CLI entry point and simulation loop |

## Strategy model

The fair-value estimator combines an EWMA mid-price with weighted inventory, order-flow, and momentum signals. The quote engine places bid and ask prices around fair value, applies an inventory adjustment, enforces a minimum spread, rounds prices to the configured tick, and prevents crossed quotes.

The adverse-selection guard monitors volume imbalance through VPIN-style fixed-volume buckets and tracks adverse fills separately for buy and sell sides. Depending on configured thresholds, it recommends spread widening, quote skewing, or a full pull with cooldown.

## Risk and execution

The risk manager validates projected position and current PnL before quote placement, checks quote size, tracks active quotes, and rejects duplicate fill identifiers. The execution engine handles quote refreshes and stale cancellations. The simulated exchange uses independent seeded random generators for latency, passive fills, and adverse-fill events.

## Reproducibility and scope

Set the agent seed in `config.yaml` or pass `--seed` to the CLI. The simulation is single-process and intended for testing strategy mechanics. It is not connected to a live exchange and should not be treated as a production trading system.


## Local opponent validation

The separate tournament harness uses deterministic noise, momentum and informed flow with price-sensitive execution. The informed opponent sees the next latent synthetic price; the maker does not. Verification run 18 completed both benchmarks and the timed Docker check. On 15 held-out scenarios each, the original 5 bps / 1000-unit configuration averaged -$1106.67, while the development-selected 15 bps / 100-unit configuration averaged -$186.53. Worst outcomes were -$2031.68 and -$586.68 respectively; maximum observed drawdowns were $2032.16 and $641.90. Neither configuration reported invariant violations in these scenarios. Positive average profitability was not achieved. These are synthetic results, not official live tournament results. The conservative 15 bps / 100-unit configuration is now selected as the default; fresh CI validation is required.

Evidence: https://github.com/sravani7-hub/adversarial-market-making-agent/actions/runs/47292618659


Fresh-seed validation (GitHub Actions run 47293333261): 25 scenarios per configuration. Baseline mean PnL -$1233.85, selected mean -$352.51; worst PnL -$3208.53 and -$1702.48; maximum drawdown $3248.50 and $1817.89; profitable runs 0/25 and 9/25; fills 10389 and 2984. Both reported zero invariant violations. Average profitability remains negative. These are synthetic scenarios, not official tournament results.
