"""Fresh-seed validation of the configured default against the original baseline."""
import json
from benchmarks.run_tournament import evaluate
from src.config import load_config

def main():
    cfg = load_config("config.yaml")
    seeds = (404, 505, 606, 707, 808)
    baseline = evaluate(5, 1000, seeds)
    selected = evaluate(cfg.market_making.base_spread_bps, cfg.market_making.max_quote_size, seeds)
    print(json.dumps({"baseline": baseline, "selected": selected}, indent=2, default=str))
    if any(row["violations"] for result in (baseline, selected) for row in result["rows"]):
        raise SystemExit("Invariant violation in final validation")

if __name__ == "__main__":
    main()
