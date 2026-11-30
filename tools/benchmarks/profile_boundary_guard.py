"""Compare the player boundary guard with its original implementation.

Runs isolated local physics, alternates measurement order, and checks complete
trajectories before reporting speed. The AI case uses a fixed 12-prediction cap
and a generous deadline so elapsed time alone cannot change the work performed.
Run alone for useful timings; this is not a production latency benchmark.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from models import soccer_logic as physics
from models.soccer_logic import FIELD_H, FIELD_W


def reference_contain_players(bodies):
    """Original guard, retained verbatim for repeatable comparison."""
    for body in bodies:
        edge = body._pitch_edge
        x, y = body.position
        nx, ny = max(edge, min(FIELD_W-edge, x)), max(edge, min(FIELD_H-edge, y))
        if nx == x and ny == y:
            continue
        vx, vy = body.velocity
        body.position = nx, ny
        body.velocity = (-vx * .5 if (x-nx)*vx > 0 else vx,
                         -vy * .5 if (y-ny)*vy > 0 else vy)
        body.space.reindex_shapes_for_body(body)


def _compare(operation, repeats, optimized):
    times = {"reference": [], "optimized": []}
    equal = True
    last = {}
    try:
        # Warm both paths before timing; cold imports are outside measurements.
        for guard in (reference_contain_players, optimized):
            physics._contain_players = guard
            operation()
        for repeat in range(repeats):
            order = ("reference", "optimized") if repeat % 2 == 0 else ("optimized", "reference")
            for name in order:
                physics._contain_players = reference_contain_players if name == "reference" else optimized
                started = time.perf_counter()
                last[name] = operation()
                times[name].append((time.perf_counter() - started) * 1000)
            equal = equal and last["reference"] == last["optimized"]
    finally:
        physics._contain_players = optimized
    medians = {key: round(statistics.median(value), 3) for key, value in times.items()}
    return {
        "repeats": repeats,
        "median_ms": medians,
        "speedup_percent": round(100 * (1 - medians["optimized"] / medians["reference"]), 1),
        "identical_results": equal,
    }


def run(repeats=30, decision_repeats=20):
    from tools.browser.verify_game_performance import isolated_environment
    isolated_environment()
    from tools.benchmarks.profile_ai import make_state
    from models import expectimax
    from models.experience_policy import using_model
    from models.search_budget import get_model_move

    optimized = physics._contain_players
    cases = []
    # Each execution starts from the same board; match data and integrations
    # never change. State copying is included equally in both measurements.
    for count in (5, 11):
        for scenario in ("attack", "defense"):
            state = make_state(physics, count, scenario, "a")

            def predict():
                return physics.simulate_kick(copy.deepcopy(state), count - 1, 0, 100, True)

            cases.append({"kind": "prediction", "players": count, "scenario": scenario,
                          **_compare(predict, repeats, optimized)})

    state = make_state(physics, 5, "defense", "a")

    def decide():
        diagnostics = {}
        move = get_model_move(expectimax, copy.deepcopy(state), True,
                              budget_s=10, max_simulations=12, diagnostics=diagnostics)
        return move, diagnostics["simulations"], diagnostics["search_stop"]

    with using_model(None):
        cases.append({"kind": "decision", "model": "expectimax", "players": 5,
                      "scenario": "defense", "simulation_cap": 12,
                      **_compare(decide, decision_repeats, optimized)})
    return {"external_services": False, "state_copy_included": True,
            "cold_imports_included": False, "cases": cases,
            "all_results_identical": all(case["identical_results"] for case in cases)}


def bounded_repeats(value):
    count = int(value)
    if not 1 <= count <= 100:
        raise argparse.ArgumentTypeError("repeats must be between 1 and 100")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=bounded_repeats, default=30)
    parser.add_argument("--decision-repeats", type=bounded_repeats, default=20)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run(args.repeats, args.decision_repeats)
    encoded = json.dumps(report, indent=2, allow_nan=False)
    print(encoded)
    if args.output:
        args.output.write_text(encoded + "\n", encoding="utf-8")
    return 0 if report["all_results_identical"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
