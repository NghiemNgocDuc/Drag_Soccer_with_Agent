"""Seeded multi-turn checks across materials and coordinated squad movement."""
from copy import deepcopy
import math
import random

import pytest

from models import search_budget, soccer_logic as physics
from tools.training.soccer_student import make_fixture


@pytest.mark.parametrize('ball_type', ['normal', 'beach', 'puck'])
@pytest.mark.parametrize('ball_size', ['small', 'normal', 'large'])
@pytest.mark.parametrize('team_movement', [False, True])
@pytest.mark.parametrize('seed', [130, 131, 134])
def test_repeated_kicks_keep_physics_finite_bounded_and_prediction_exact(
        ball_type, ball_size, team_movement, seed):
    state = make_fixture(seed)
    state.update(ball_type=ball_type, ball_size=ball_size,
                 team_movement=team_movement, win_goal_limit=100,
                 ball_bounciness='high' if seed % 2 else 'normal')
    rng = random.Random(seed)
    original_stats = [[deepcopy(p['stats']) for p in state[key]]
                      for key in ('players_a', 'players_b')]
    ignored = {'referee', 'turn_start_time', 'move_history', 'snapshots', 'history'}
    for turn in range(12):
        side = state['is_player_a']
        roster = state['players_a' if side else 'players_b']
        index = min(range(5), key=lambda i: math.hypot(
            roster[i]['x'] - state['ball']['x'], roster[i]['y'] - state['ball']['y']))
        player = roster[index]
        angle = math.degrees(math.atan2(state['ball']['y'] - player['y'],
                                       state['ball']['x'] - player['x']))
        angle += rng.choice([0, 0, -15, 15, 180])
        power = (100, 100, 50, 1, 0, 80)[turn % 6]
        before = deepcopy(state)
        search = search_budget.SearchBudget(state, side, None, 30, 2)
        token = search_budget._current.set(search)
        try:
            predicted, expected_goal, successor = physics.simulate_transition(
                state, index, angle, power, side)
        finally:
            search_budget._current.reset(token)
        assert state == before, 'Prediction mutated the live board'
        trajectory, goal, *_ = physics.apply_kick(state, index, angle, power, side)
        assert goal == expected_goal
        assert {k: v for k, v in successor.items() if k not in ignored} == {
            k: v for k, v in state.items() if k not in ignored}
        assert predicted[-1]['t'] == trajectory[-1]['t']
        assert trajectory[0]['t'] == 0
        assert all(a['t'] < b['t'] for a, b in zip(trajectory, trajectory[1:]))
        assert state['kick_count'] == before['kick_count'] + 1
        assert state['score_a'] + state['score_b'] == (
            before['score_a'] + before['score_b'] + int(goal is not None))
        for frame in trajectory:
            assert all(math.isfinite(frame[k]) for k in ('x', 'y', 'z', 't'))
            assert frame['z'] == 0, 'Ordinary kicks must stay grounded'
            assert physics._MARGIN <= frame['y'] <= physics.FIELD_H - physics._MARGIN
            assert -physics._GOAL_DEPTH <= frame['x'] <= physics.FIELD_W + physics._GOAL_DEPTH
            for team, key in enumerate(('a', 'b')):
                assert len(frame[key]) == 5
                for i, point in enumerate(frame[key]):
                    edge = physics._MARGIN + 5 + physics._get_player_radius(original_stats[team][i])
                    assert edge - .051 <= point['x'] <= physics.FIELD_W - edge + .051
                    assert edge - .051 <= point['y'] <= physics.FIELD_H - edge + .051
        assert [[p['stats'] for p in state[key]] for key in ('players_a', 'players_b')] == original_stats
