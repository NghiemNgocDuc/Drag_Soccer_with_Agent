"""Lookahead successors share physical commits without changing live matches."""
from contextlib import contextmanager
from copy import deepcopy
import math
import threading

import pytest

from models import search_budget as budget, soccer_logic as physics
from models.formations import formation_catalog
from models.player_plans import advance_plans, normalize_plans


@contextmanager
def active_search(state, side=True, **kwargs):
    search = budget.SearchBudget(state, side, None, 10, 20, **kwargs)
    token = budget._current.set(search)
    try:
        yield search
    finally:
        budget._current.reset(token)


def physical_state(state):
    return {key: value for key, value in state.items()
            if key not in ("move_history", "snapshots", "history", "referee", "turn_start_time")}


@pytest.mark.parametrize("side", [True, False])
@pytest.mark.parametrize("count", [1, 5, 11])
@pytest.mark.parametrize("material", ["normal", "puck"])
def test_successor_matches_live_full_roster_commit_without_mutation(side, count, material):
    state = physics.new_soccer_state(mode="aivai", player_count=count, half_length=0)
    state["ball_type"] = material
    for suffix in ("a", "b"):
        for index, player in enumerate(state["players_" + suffix]):
            player["stats"] = dict(size=35 + index, power=70, weight=65, agility=30)
    state["move_history"] = [{"old": True}]
    state["snapshots"] = [{"old": True}]
    state["history"] = [{"old": True}]
    before = deepcopy(state)
    with active_search(state, side):
        trajectory, scored, successor = physics.simulate_transition(state, count - 1, 0 if side else 180, 80, side)
    live = deepcopy(state)
    actual, actual_goal, *_ = physics.apply_kick(live, count - 1, 0 if side else 180, 80, side)
    assert state == before
    assert physical_state(successor) == physical_state(live)
    assert (trajectory[-1]["a"], trajectory[-1]["b"], scored) == (actual[-1]["a"], actual[-1]["b"], actual_goal)
    assert successor["move_history"] == successor["snapshots"] == successor["history"] == []
    assert successor["turn_start_time"] == before["turn_start_time"]
    successor["players_a"][0]["stats"]["power"] = 1
    assert state == before


@pytest.mark.parametrize("side", [True, False])
@pytest.mark.parametrize("terminal", [True, False])
def test_goal_resets_custom_positions_roles_stats_and_plan_progress(side, terminal):
    state = physics.new_soccer_state(mode="aivai", half_length=0, win_goal_limit=1 if terminal else 5)
    lineup = deepcopy(formation_catalog()[0]["positions"])
    lineup[1].update(role="attacker", x=.41, y=.75)
    lineup[4].update(role="defender", x=.19, y=.25)
    for suffix in ("a", "b"):
        state["custom_lineup_" + suffix] = deepcopy(lineup)
        plans = normalize_plans(None)
        plans[1] = {"mode": "route", "points": [{"x": .4, "y": .3}, {"x": .5, "y": .3}]}
        state["player_plans_" + suffix] = plans
        state["player_plan_progress_" + suffix] = [0, 1, 0, 0, 0]
        for player in state["players_" + suffix]:
            player["stats"] = dict(size=60, power=80, weight=50, agility=40)
    physics._reset_players(state)
    state["ball"].update(x=1340 if side else 60, y=437.5)
    state["players_a" if side else "players_b"][4].update(x=1290 if side else 110, y=437.5)
    state["players_b" if side else "players_a"][0]["y"] = 300
    before = deepcopy(state)
    with active_search(state, side):
        _, scored, successor = physics.simulate_transition(state, 4, 0 if side else 180, 80, side)
    live = deepcopy(state)
    _, actual_goal, *_ = physics.apply_kick(live, 4, 0 if side else 180, 80, side)
    assert scored == actual_goal == ("A" if side else "B")
    assert physical_state(successor) == physical_state(live)
    assert successor["game_over"] is terminal
    assert successor["winner"] == (("A" if side else "B") if terminal else None)
    assert successor["player_plan_progress_a"] == successor["player_plan_progress_b"] == [0] * 5
    assert successor["ball"] == {"x": 700, "y": 437.5, "z": 0.0}
    assert state == before


def test_transition_reuses_pair_cache_and_returns_independent_successors(monkeypatch):
    state = physics.new_soccer_state(mode="aivai", half_length=0)
    original = physics._build_space
    worlds = []
    def build(board):
        worlds.append(True)
        return original(board)
    monkeypatch.setattr(physics, "_build_space", build)
    with active_search(state) as search:
        pair = physics.simulate_kick(state, 4, 0, 80, True)
        trajectory, scored, first = physics.simulate_transition(state, 4, 360, 80, True)
        first["players_a"][0]["x"] = -999
        _, _, second = physics.simulate_transition(state, 4, 0, 80, True)
        assert (trajectory, scored) == pair
        assert second["players_a"][0]["x"] != -999
        assert search.simulations == 1 and search.cache_hits == 2
    assert worlds == [True]


def test_sparse_prediction_preserves_waypoint_entered_then_left():
    state = physics.new_soccer_state(mode="aivai", half_length=0)
    state["players_a"][4].update(x=450, y=300)
    plans = normalize_plans(None)
    plans[4] = {"mode": "route", "points": [{"x": 486 / 1400, "y": 323 / 875},
                                             {"x": .5, "y": 300 / 875}]}
    state["player_plans_a"] = normalize_plans(plans)
    before = deepcopy(state)
    with active_search(state):
        sparse, _, successor = physics.simulate_transition(state, 4, 0, 100, True)
    # The narrow visit is between search samples. Replaying those samples alone
    # loses it; the physical-step tracker must carry it into both successors.
    decimated = deepcopy(state)
    advance_plans(decimated, sparse)
    assert decimated["player_plan_progress_a"][4] == 0
    assert successor["player_plan_progress_a"][4] == 1
    live = deepcopy(state)
    trajectory, *_ = physics.apply_kick(live, 4, 0, 100, True)
    assert any(math.hypot(pt["a"][4]["x"] - 486, pt["a"][4]["y"] - 323) <= 24 for pt in trajectory)
    assert physical_state(successor) == physical_state(live)
    assert state == before


def test_transition_freezes_timed_periods_without_reading_wall_clock(monkeypatch):
    state = physics.new_soccer_state(mode="aivai", half_length=45)
    state["start_time"] = state["turn_start_time"] = 1.0
    before = deepcopy(state)
    monkeypatch.setattr(physics.time, "time", lambda: pytest.fail("Lookahead read the real clock"))
    _, _, successor = physics.simulate_transition(state, 4, 0, 0, True)
    assert successor["period"] == "regular_first"
    assert successor["start_time"] == successor["turn_start_time"] == 1.0
    assert not successor["game_over"] and not successor["penalty_shootout"]
    assert successor["kick_count"] == 1 and successor["is_player_a"] is False
    assert state == before


@pytest.mark.parametrize("change", [{"penalty_shootout": True}, {"game_over": True}, {"match_started": False}])
def test_unsupported_transitions_reject_before_physics(change, monkeypatch):
    state = physics.new_soccer_state()
    state.update(change)
    monkeypatch.setattr(physics, "_build_space", lambda *_: pytest.fail("Unsupported transition ran physics"))
    with pytest.raises(ValueError):
        physics.simulate_transition(state, 4, 0, 80, True)


def test_cancellation_never_commits_or_caches_partial_transition(monkeypatch):
    state = physics.new_soccer_state(mode="aivai", half_length=0)
    before = deepcopy(state)
    cancelled = threading.Event()
    original = physics.pymunk.Space.step
    steps = []
    def step(space, dt):
        steps.append(dt)
        original(space, dt)
        if len(steps) == 2:
            cancelled.set()
    monkeypatch.setattr(physics.pymunk.Space, "step", step)
    with active_search(state, cancelled=cancelled) as search:
        with pytest.raises(budget.SearchFinished):
            physics.simulate_transition(state, 4, 0, 100, True)
        assert search.cache == {} and search.simulations == 1
    assert state == before
    assert 2 <= len(steps) <= 24
