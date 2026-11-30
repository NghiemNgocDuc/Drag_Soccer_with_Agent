"""Benchmark reports retain independent decisions and never invent repeat evidence."""
from copy import deepcopy
import math
import random
import sys
from types import ModuleType

import pytest

from tools.benchmarks import profile_ai as profile


def outcome(progress, *, goal=None):
    return {"ball_displacement_px": abs(progress), "forward_progress_px": progress,
            "scored": goal, "ours_closer_to_ball": progress > 0}


def repeat(ordinal, seed, progress, *, decision_ms=10, legal=True, goal=None):
    return {"repeat": ordinal, "seed": seed, "move": [4, 0, 80],
            "legal_move": legal, "outcome": outcome(progress, goal=goal),
            "decision_ms": decision_ms, "cpu_ms": decision_ms / 2,
            "simulations": 2, "simulation_calls": 3, "physics_ms": decision_ms / 2,
            "search_info": {"cache_hits": 1}}


def result(*, rows=None, legacy=False, side="a", status="ok"):
    data = {"model": "test", "players": 5, "scenario": "attack", "side": side,
            "status": status, "median_ms": 10, "max_ms": 20, "median_simulations": 2,
            "move": [4, 0, 80], "legal_move": True, "outcome": outcome(12), "repeats": 4}
    if not legacy:
        data["repeat_results"] = rows or []
    return data


def test_worker_retains_every_seed_move_and_outcome_outside_decision_timer(monkeypatch):
    from models import search_budget, soccer_logic as physics
    from tools.browser import verify_game_performance

    monkeypatch.setattr(verify_game_performance, "isolated_environment", lambda: None)
    clock = {"wall": 0.0, "cpu": 0.0}
    monkeypatch.setattr(profile.time, "perf_counter", lambda: clock["wall"])
    monkeypatch.setattr(profile.time, "process_time", lambda: clock["cpu"])
    module = ModuleType("profile_test_model")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(profile, "catalog", lambda: {"test": module.__name__})
    state = {"players_a": [{"x": 1, "y": 2}], "players_b": [{"x": 3, "y": 4}],
             "ball": {"x": 2, "y": 2}, "power_cap": 100}
    monkeypatch.setattr(profile, "make_state", lambda *_: deepcopy(state))
    monkeypatch.setattr(physics, "_build_space", lambda *_: None)

    def simulate(*args, **kwargs):
        physics._build_space()
        clock["wall"] += .001
        clock["cpu"] += .0005
        return [], None

    monkeypatch.setattr(physics, "simulate_kick", simulate)
    observed_random = []

    def choose(model, current, side, diagnostics):
        observed_random.append(random.random())
        current["ball"]["x"] += 999  # Each decision must receive an independent board.
        for _ in range(5):
            physics.simulate_kick()
        clock["wall"] += .002 * len(observed_random)
        clock["cpu"] += .001 * len(observed_random)
        diagnostics.update(simulations=5, cache_hits=len(observed_random), search_stop="simulation_limit")
        return (0, 10 * len(observed_random), 105 if len(observed_random) == 1 else 80)

    monkeypatch.setattr(search_budget, "get_model_move", choose)
    monkeypatch.setattr(physics, "normalize_kick", lambda _state, index, angle, power, _side:
                        (index, angle, min(100, power)))
    checked = []

    def verify(_physics, board, move, side):
        assert board == state
        checked.append(list(move))
        # Expensive verification must not contaminate decision timing or counts.
        physics._build_space()
        clock["wall"] += 10
        clock["cpu"] += 5
        return outcome(10 if move[2] == 100 else -5, goal=None if move[2] == 100 else "B")

    monkeypatch.setattr(profile, "move_outcome", verify)
    reports = []
    monkeypatch.setattr(profile, "emit", lambda row: reports.append(deepcopy(row)))
    assert profile.worker("test", 1, "attack", 2, "a", "bounded") == 0
    report = reports[-1]
    rows = report["repeat_results"]
    assert [(row["repeat"], row["seed"]) for row in rows] == [(1, 100), (2, 101)]
    assert observed_random == [random.Random(seed).random() for seed in (100, 101)]
    assert [row["move"] for row in rows] == checked == [[0, 10, 100], [0, 20, 80]]
    assert [row["legal_move"] for row in rows] == [False, True]
    assert [row["outcome"]["forward_progress_px"] for row in rows] == [10, -5]
    assert [row["decision_ms"] for row in rows] == pytest.approx([7, 9])
    assert [row["cpu_ms"] for row in rows] == pytest.approx([3.5, 4.5])
    assert [row["physics_ms"] for row in rows] == pytest.approx([5, 5])
    assert [row["simulations"] for row in rows] == [5, 5]
    assert [row["simulation_calls"] for row in rows] == [5, 5]
    assert [row["search_info"]["cache_hits"] for row in rows] == [1, 2]
    assert report["move"] == rows[-1]["move"]
    assert report["outcome"] == rows[-1]["outcome"]
    assert report["fallback_info"] == [row["search_info"] for row in rows]
    assert report["median_ms"] == pytest.approx(8)
    progress = [row for row in reports if row["status"] == "running" and row["simulation_calls"] == 5]
    assert len(progress) == 2 and all("repeat_results" not in row for row in progress)
    starts = [row for row in reports if row["status"] == "running" and row["simulation_calls"] == 0]
    assert [len(row["repeat_results"]) for row in starts] == [0, 1]


@pytest.mark.parametrize("side", [True, False])
def test_scoring_outcome_uses_physical_endpoint_rosters_before_kickoff_reset(side):
    from models import soccer_logic as physics, tactics

    state = physics.new_soccer_state(player_count=3, half_length=0)
    state["ball"].update(x=1050, y=437.5)
    for key, points in (("players_a", [(90, 437.5), (995, 437.5), (1160, 650)]),
                        ("players_b", [(1300, 650), (950, 250), (850, 650)])):
        for pawn, (x, y) in zip(state[key], points):
            pawn.update(x=x, y=y)
    if not side:
        original = deepcopy(state)
        state["ball"]["x"] = physics.FIELD_W - state["ball"]["x"]
        for key, opposite in (("players_a", "players_b"), ("players_b", "players_a")):
            state[key] = [{**pawn, "x": physics.FIELD_W - pawn["x"]} for pawn in original[opposite]]
    move = tactics.quick_move(state, side)
    applied = deepcopy(state)
    trajectory, goal, *_ = physics.apply_kick(applied, *move, side)
    assert goal == ("A" if side else "B")
    final = trajectory[-1]
    ours = final["a" if side else "b"]
    theirs = final["b" if side else "a"]
    distance = lambda roster: min(math.hypot(p["x"] - final["x"], p["y"] - final["y"]) for p in roster)
    assert distance(ours) != pytest.approx(distance(applied["players_a" if side else "players_b"]))
    before = deepcopy(state)
    report = profile.move_outcome(physics, state, move, side)
    assert report["scored"] == goal
    assert report["our_nearest_distance_px"] == round(distance(ours), 3)
    assert report["opponent_nearest_distance_px"] == round(distance(theirs), 3)
    assert report["ours_closer_to_ball"] == (distance(ours) < distance(theirs))
    assert state == before


def test_summary_counts_all_repeats_but_does_not_expand_legacy_final_outcome():
    modern = result(rows=[repeat(1, 100, 20, decision_ms=2, goal="A"),
                          repeat(2, 101, -30, decision_ms=40, legal=False, goal="B")])
    legacy = result(legacy=True, side="b")
    legacy["outcome"] = outcome(4, goal="B")
    del legacy["legal_move"]
    failed = result(rows=[repeat(1, 100, 999)], status="timeout")
    report = profile.summarize([modern, legacy, failed])["test"]
    assert report["completed"] == 2 and report["total"] == 3
    assert report["repeat_latency"] == {
        "observed_repeats": 2, "median_ms": 21, "p95_ms": 40, "max_ms": 40,
        "percentile_method": "nearest_rank"}
    quality = report["quality_proxies"]
    assert quality["observed_decisions"] == quality["observed_outcomes"] == 3
    assert quality["legal_decisions"] == quality["illegal_decisions"] == quality["legality_not_recorded"] == 1
    assert quality["goals"] == 2 and quality["own_goals"] == 1
    assert quality["median_forward_progress_px"] == 4
    assert report["legacy_final_outcome_cases"] == 1
    assert "not match win rate" in quality["note"]
    # Historical case-level fields retain their original meaning.
    assert report["moving_ball_cases"] == 2 and report["median_ms"] == 10


def test_compare_pairs_matching_seed_and_ordinal_not_final_outcomes_or_list_order():
    old = result(rows=[repeat(1, 100, 10, decision_ms=30), repeat(2, 101, -40, decision_ms=50)])
    new = result(rows=[repeat(2, 101, 20, decision_ms=20), repeat(1, 999, 900),
                       repeat(3, 100, 800)])
    before, after = {"results": [old]}, {"results": [new]}
    originals = deepcopy((before, after))
    report = profile.compare(before, after)
    assert report["matched_cases"] == report["matched_repeats"] == 1
    pairs = report["cases"][0]["repeat_pairs"]
    assert len(pairs) == 1 and pairs[0]["repeat"] == 2 and pairs[0]["seed"] == 101
    assert pairs[0]["before"]["outcome"]["forward_progress_px"] == -40
    assert report["before_paired_repeat_latency"]["median_ms"] == 50
    assert report["after_paired_repeat_latency"]["median_ms"] == 20
    assert report["after_paired_quality_proxies"]["median_forward_progress_px"] == 20
    assert (before, after) == originals


def test_legacy_comparison_keeps_case_fields_without_claiming_paired_repeats():
    old = result(legacy=True)
    del old["side"]  # Earliest profiles only measured team A.
    new = result(rows=[repeat(1, 100, 50)])
    report = profile.compare({"results": [old]}, {"results": [new]})
    assert report["matched_cases"] == 1 and report["matched_repeats"] == 0
    assert report["cases"][0]["before_outcome"] == old["outcome"]
    assert report["cases"][0]["before_recorded_repeats"] == 0
    assert report["cases"][0]["after_recorded_repeats"] == 1
    assert report["before_paired_repeat_latency"]["median_ms"] is None
    assert report["before_paired_quality_proxies"]["observed_outcomes"] == 0
    assert "missing repeat evidence is not reconstructed" in report["note"]


def test_missing_legacy_outcome_is_checked_once_without_fabricating_repeats(monkeypatch):
    old, new = result(legacy=True), result(rows=[repeat(1, 100, 5)])
    del old["outcome"]
    calls = []
    monkeypatch.setattr(profile, "make_state", lambda *_: {"fixture": True})
    monkeypatch.setattr(profile, "move_outcome", lambda *args:
                        calls.append(args) or outcome(7))
    report = profile.compare({"results": [old]}, {"results": [new]})
    assert len(calls) == 1 and calls[0][2] == old["move"]
    assert report["cases"][0]["before_outcome"] == outcome(7)
    assert report["matched_repeats"] == 0
    assert "outcome" not in old


def test_unfinished_cases_are_excluded_from_repeat_comparison():
    old = result(rows=[repeat(1, 100, 5)])
    new = result(rows=[repeat(1, 100, 5)], status="timeout")
    report = profile.compare({"results": [old]}, {"results": [new]})
    assert report["matched_cases"] == report["matched_repeats"] == 0
    assert report["before_paired_repeat_latency"]["p95_ms"] is None
