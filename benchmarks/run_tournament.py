"""Compare strategy parameters on separate development and held-out seeds."""
import json
import statistics
from src.simulation.tournament import run_tournament
from src.config import load_config

def evaluate(spread, size, seeds):
    rows = []
    for seed in seeds:
        for toxicity in (0.0, 0.1, 0.3, 0.5, 0.8):
            cfg = load_config("config.yaml")
            cfg.agent.seed = seed
            cfg.exchange.adverse_selection_probability = toxicity
            cfg.market_making.base_spread_bps = spread
            cfg.market_making.max_quote_size = size
            m = run_tournament(cfg)
            rows.append(dict(seed=seed, toxicity=toxicity,
                             pnl=float(m["realized_pnl"] + m["unrealized_pnl"]),
                             position=float(m["position"]), fills=m["total_fills"], max_drawdown=m["max_drawdown"], opponents=m["opponents"],
                             violations=m["invariant_violations"], halted=m["risk_halted"]))
    return dict(spread=spread, size=size, mean_pnl=statistics.mean(r["pnl"] for r in rows),
                worst_pnl=min(r["pnl"] for r in rows), rows=rows)

def main():
    development = [evaluate(s, q, (42, 43, 44)) for s in (5, 15, 30, 60) for q in (100, 300, 1000)]
    eligible = [r for r in development if all(not x["violations"] for x in r["rows"]) and all(x["fills"] > 0 for x in r["rows"])]
    if not eligible:
        raise RuntimeError("No eligible strategy")
    best = max(eligible, key=lambda r: r["mean_pnl"])
    held_out = [evaluate(5, 1000, (101, 202, 303)), evaluate(best["spread"], best["size"], (101, 202, 303))]
    print(json.dumps(dict(development=development, held_out=held_out), indent=2))

if __name__ == "__main__":
    main()
