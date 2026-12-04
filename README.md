# Adversarial Market-Making Agent

A Python simulation of a two-sided market-making agent with fair-value estimation, inventory-aware quoting, adverse-selection signals, risk controls, and a simulated exchange.

## Project source

The complete source tree, tests, configuration, and documentation are included in [`adversarial-market-making-agent.zip`](./adversarial-market-making-agent.zip). Download the archive and extract it to work with the project files.

## Verification

The included test suite was run locally: **96 tests passed**. A one-second CLI smoke test also completed successfully. These checks validate the included tests and basic runtime path; no production trading or profitability claims are made.

## Run after extraction

```bash
pip install -e ".[dev]"
python -m pytest -q
python -m src.agent --config config.yaml --duration 10 --seed 42
```

This is a simulation and educational project. It does not connect to a live exchange and does not guarantee profitability.