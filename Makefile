# Adversarial Market-Making Agent - Makefile

.PHONY: help build run test test-cov lint type-check clean docker-build docker-run

help:
	@echo "Adversarial Market-Making Agent - Available targets:"
	@echo "  build         - Install dependencies in virtual environment"
	@echo "  run           - Run simulation (default 60s)"
	@echo "  run-quick     - Run quick simulation (10s)"
	@echo "  test          - Run all tests"
	@echo "  test-cov      - Run tests with coverage"
	@echo "  test-inv      - Run invariant tests only"
	@echo "  lint          - Run ruff linter"
	@echo "  type-check    - Run mypy type checker"
	@echo "  format        - Format code with ruff"
	@echo "  docker-build  - Build Docker image"
	@echo "  docker-run    - Run Docker container"
	@echo "  clean         - Remove build artifacts"

# Local development
build:
	python -m venv .venv
	.venv/bin/pip install --upgrade pip setuptools wheel
	.venv/bin/pip install -e .[dev]

run: build
	.venv/bin/python -m src.agent --config config.yaml --duration 60 --seed 42

run-quick: build
	.venv/bin/python -m src.agent --config config.yaml --duration 10 --seed 42

# Testing
test: build
	.venv/bin/pytest -v

test-cov: build
	.venv/bin/pytest --cov=src --cov-report=term-missing --cov-report=html

test-inv: build
	.venv/bin/pytest tests/test_risk_invariants.py tests/test_vpin.py -v

test-integration: build
	.venv/bin/pytest tests/test_integration.py -v

# Code quality
lint: build
	.venv/bin/ruff check src tests

format: build
	.venv/bin/ruff format src tests

type-check: build
	.venv/bin/mypy src

# Docker
docker-build:
	docker build -t market-making-agent .

docker-run: docker-build
	docker run --rm market-making-agent

docker-run-quick: docker-build
	docker run --rm market-making-agent python -m src.agent --duration 10 --seed 42

docker-run-debug: docker-build
	docker run --rm market-making-agent python -m src.agent --duration 30 --seed 123 --log-level DEBUG

# Cleanup
clean:
	rm -rf .venv __pycache__ src/__pycache__ tests/__pycache__
	rm -rf .mypy_cache .ruff_cache .pytest_cache htmlcov
	rm -rf output/*.json output/*.log
	docker rmi market-making-agent 2>/dev/null || true

# CI simulation
ci: docker-build
	docker run --rm market-making-agent python -m src.agent --duration 60 --seed 42 --log-level ERROR
	.venv/bin/pytest -x -q