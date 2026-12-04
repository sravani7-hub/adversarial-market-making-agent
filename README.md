# Adversarial Market-Making Agent

A Python simulation of a two-sided market-making agent. It estimates fair value from market microstructure signals, generates bid/ask quotes, manages inventory and order lifecycle, and applies risk controls against adverse selection and toxic order flow.

## Features

- **Fair-value estimation:** EWMA mid-price and spread, order-flow imbalance, inventory skew, and short-term momentum.
- **Quote generation:** configurable spread floor, inventory-aware quote skew, tick rounding, and bid/ask crossing prevention.
- **Adverse-selection signals:** VPIN-style volume buckets and per-side fill-asymmetry tracking.
- **Risk controls:** position and loss thresholds, stale-quote cancellation, duplicate-fill detection, and client-order-ID checks.
- **Simulated exchange:** price-time-priority order book, configurable fill/adverse-flow probabilities, and seeded random generators.
- **Reproducible tests:** unit, invariant, and end-to-end coverage.

## Repository layout

```text
adversarial-market-making-agent/
├── .dockerignore
├── .gitignore
├── .github/
│   └── workflows/
│       └── ci.yml
├── README.md
├── SUBMISSION.md
├── Dockerfile
├── Makefile
├── config.yaml
├── pyproject.toml
├── requirements.lock
├── benchmarks/
│   ├── run_benchmark.py
│   ├── run_tournament.py
│   └── validate_final.py
├── docs/
│   ├── ARCHITECTURE.md
│   └── Adversarial_Market_Making_Agent_Documentation.docx
├── src/
│   ├── __init__.py
│   ├── agent.py
│   ├── config.py
│   ├── execution/
│   │   ├── engine.py
│   │   └── exchange.py
│   ├── market_data/
│   │   ├── ingestion.py
│   │   └── types.py
│   ├── pricing/
│   │   └── fair_value.py
│   ├── risk/
│   │   └── manager.py
│   ├── simulation/
│   │   ├── opponents.py
│   │   └── tournament.py
│   └── strategy/
│       └── quote_engine.py
└── tests/
    ├── test_adverse_selection.py
    ├── test_fair_value.py
    ├── test_integration.py
    ├── test_quote_engine.py
    ├── test_risk_invariants.py
    ├── test_stress.py
    ├── test_tournament.py
    └── test_vpin.py
```

## Quick start

Python 3.11 or newer is required.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.lock
pip install -e ".[dev]" -c requirements.lock
```

Run a short simulation:

```bash
python -m src.agent --config config.yaml --duration 10 --seed 42 --log-level INFO
```

Run the complete test suite:

```bash
python -m pytest -q
```

Docker is also supported. The runtime dependencies are version-locked; the three-minute cold-build target must be measured on the evaluation host:

```bash
docker build -t adversarial-market-making-agent .
docker run --rm adversarial-market-making-agent --duration 10 --seed 42
```

## Configuration

All strategy, risk, adverse-selection, exchange, and agent parameters are defined in `config.yaml`. The configuration is loaded and validated through Pydantic models. Important defaults include a 5 bps minimum spread, a target position of 1,000, a maximum position of 5,000, and 90% position/loss buffers.

## Verification

The original test suite completed locally with **96 passed** before the risk-control changes. Additional stress regressions cover outstanding exposure, expiry, latched loss halt and repeated simulations; see GitHub Actions for current results. A one-second CLI smoke test also completed successfully with seed `42`. These are functional checks, not claims of production trading performance or a formal latency benchmark.

## Limitations

This is a simulation and educational project, not a production trading system. It does not connect to a live exchange, guarantee profitability, or model all real-world market microstructure effects. Benchmark figures should be generated in the target environment before being used in a submission or performance claim.

## Documentation

- [Architecture and design](docs/ARCHITECTURE.md)
- [Technical submission](SUBMISSION.md)
- [Detailed report](docs/Adversarial_Market_Making_Agent_Documentation.docx)


## Local opponent evaluation

Run `python -m benchmarks.run_tournament` from the repository root after installing dependencies. This separate synthetic evaluation uses price-sensitive noise, momentum and informed flow, with the next latent price visible only to the informed opponent. It reports PnL, drawdown, fills and invariant checks on development and held-out seeds. The original random-fill benchmark is retained for comparison, not as evidence of live profitability. The default now uses the development-selected 15 bps spread and 100-unit maximum quote size. Run 18 showed reduced losses, not positive average profitability; see docs/ARCHITECTURE.md. CI run 26 passed all stages. This is not an official tournament integration.

Fresh-seed validation: `python -m benchmarks.validate_final`. This compares the configured default with the original baseline on five additional seeds and five toxicity levels. Results are uploaded by CI.


Fresh-seed validation (GitHub Actions run 47293333261): 25 scenarios per configuration. Baseline mean PnL -$1233.85, selected mean -$352.51; worst PnL -$3208.53 and -$1702.48; maximum drawdown $3248.50 and $1817.89; profitable runs 0/25 and 9/25; fills 10389 and 2984. Both reported zero invariant violations. Average profitability remains negative. These are synthetic scenarios, not official tournament results.
