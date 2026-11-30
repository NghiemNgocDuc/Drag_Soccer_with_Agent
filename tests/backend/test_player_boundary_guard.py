"""The faster guard preserves repairs and full physical outcomes."""
import copy
from types import SimpleNamespace

import pytest

from models import soccer_logic as physics
from tools.benchmarks.profile_ai import make_state
from tools.benchmarks.profile_boundary_guard import reference_contain_players


@pytest.mark.parametrize("position,velocity,expected_position,expected_velocity", [
    ((700, 400), (100, -60), (700, 400), (100, -60)),
    ((40, 40), (-100, -60), (40, 40), (-100, -60)),
    ((1360, 835), (100, 60), (1360, 835), (100, 60)),
    ((39, 400), (-100, -60), (40, 400), (50, -60)),
    ((39, 400), (100, -60), (40, 400), (100, -60)),
    ((1361, 400), (100, -60), (1360, 400), (-50, -60)),
    ((700, 39), (100, -60), (700, 40), (100, 30)),
    ((700, 836), (100, 60), (700, 835), (100, -30)),
    ((39, 836), (-100, 60), (40, 835), (50, -30)),
    ((1361, 39), (100, -60), (1360, 40), (-50, 30)),
    ((float("nan"), 400), (100, -60), (1360, 400), (100, -60)),
    ((700, float("nan")), (100, -60), (700, 835), (100, -60)),
    ((float("inf"), 400), (100, -60), (1360, 400), (-50, -60)),
    ((float("-inf"), 400), (-100, -60), (40, 400), (50, -60)),
])
def test_boundary_repair_and_velocity_contract(position, velocity, expected_position, expected_velocity):
    # Non-finite cases use a lightweight body: passing NaN into native physics
    # is unsafe, but the fast branch must still preserve the old repair path.
    reindexed = []
    body = SimpleNamespace(position=position, velocity=velocity, _pitch_edge=40,
                           space=SimpleNamespace(reindex_shapes_for_body=reindexed.append))
    physics._contain_players([body])
    assert body.position == expected_position
    assert body.velocity == expected_velocity
    assert bool(reindexed) == (position != expected_position)
    assert len(reindexed) <= 1


@pytest.mark.parametrize("count", [5, 11])
@pytest.mark.parametrize("scenario", ["attack", "defense"])
@pytest.mark.parametrize("side", ["a", "b"])
def test_complete_trajectories_match_original_guard(monkeypatch, count, scenario, side):
    state = make_state(physics, count, scenario, side)
    # Exercise varying radii, masses and movement while preserving each fixture.
    for roster in (state["players_a"], state["players_b"]):
        for index, player in enumerate(roster):
            player["stats"].update(size=20 + (index * 17) % 81,
                                   agility=20 + (index * 23) % 81)
    optimized = physics._contain_players
    move = (count - 1, 0 if side == "a" else 180, 100, side == "a")
    monkeypatch.setattr(physics, "_contain_players", reference_contain_players)
    reference = physics.simulate_kick(copy.deepcopy(state), *move)
    monkeypatch.setattr(physics, "_contain_players", optimized)
    actual = physics.simulate_kick(copy.deepcopy(state), *move)
    assert actual == reference
