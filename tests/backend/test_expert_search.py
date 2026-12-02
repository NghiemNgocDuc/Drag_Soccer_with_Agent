"""Completed reply comparisons, fallback tiers and real successor integration."""
from copy import deepcopy
import math

import pytest

from models import expert_search as expert, search_budget as budget, soccer_logic as physics
from models import expectimax, student_policy


def test_cutoff_keeps_last_complete_reply_tier(monkeypatch):
    state = physics.new_soccer_state(mode='aivai', half_length=0)
    moves = [(1, 0.0, 50.0), (2, 0.0, 50.0), (3, 0.0, 50.0)]
    monkeypatch.setattr(expert, 'ordered_candidates', lambda *_a, **_k: moves)
    monkeypatch.setattr(expert, 'tactical_candidates', lambda *_a, **_k: [(4, 180.0, 80.0), (4, 175.0, 80.0)])

    def transition(board, index, angle, power, side):
        search = budget.current_search()
        search.begin()
        result = ([dict(x=700, y=400, root=index)], None)
        search.record(board, (index, angle, power), side, result)
        return *result, {**deepcopy(board), 'root': index}

    def reply(board, *_args):
        budget.current_search().begin()
        return [dict(x=700, y=400, threat={1: 1000, 2: 0, 3: 200}[board['root']])], None

    def score(_state, _side, move, trajectory, _goal, **_kwargs):
        return trajectory[-1].get('threat', {1: 300, 2: 200, 3: 100}.get(move[0], 0))

    monkeypatch.setattr(physics, 'simulate_transition', transition)
    monkeypatch.setattr(physics, 'simulate_kick', reply)
    monkeypatch.setattr(expert, 'evaluate_outcome', score)
    from models import tactics
    monkeypatch.setattr(tactics, 'evaluate_outcome', score)
    with student_policy.using_model(None):
        # Three roots, then three replies publish a complete tier. The seventh
        # world begins the next tier but cannot replace the completed choice.
        for limit, expected, depth in ((2, moves[0], 0), (5, moves[0], 0), (7, moves[1], 1)):
            info = {}
            actual = budget.get_model_move(expectimax, deepcopy(state), True,
                                            max_simulations=limit, budget_s=10, diagnostics=info)
            assert actual == expected
            assert info['reply_depth'] == depth and info['simulations'] == limit
            assert info['search_stop'] == 'simulation_limit'


@pytest.mark.parametrize('side', [True, False])
def test_real_teacher_matches_updated_opponent_board_and_keeps_input(side):
    state = physics.new_soccer_state(mode='aivai', half_length=0)
    before = deepcopy(state)
    from models.experience_policy import using_model
    with using_model(None):
        rows = expert.rank_root_moves(state, side, max_candidates=3, reply_candidates=2,
                                     candidates=[(1, 0.0, 30.0), (2, 90.0, 30.0), (4, 180.0, 30.0)])
    assert state == before and len(rows) == 3
    assert all(math.isfinite(row['value']) and row['replies_evaluated'] <= 2 for row in rows)
    assert rows == sorted(rows, key=lambda row: (-row['value'], row['baseline_rank']))
    row = next(row for row in rows if row['scored'] is None)
    _, _, next_state = physics.simulate_transition(state, *row['move'], side)
    replies = expert.tactical_candidates(next_state, not side, max_candidates=2)
    with using_model(None):
        threat = max(0, *(expert.evaluate_outcome(next_state, not side, move,
                           *physics.simulate_kick(next_state, *move, not side)) for move in replies))
    assert row['reply_value'] == pytest.approx(threat)


def test_student_shortlist_keeps_safety_seeds_and_only_supplied_legal_moves(monkeypatch):
    state = physics.new_soccer_state(mode='aivai', half_length=0)
    moves = [(4, float(i * 15), 80.0) for i in range(12)]
    monkeypatch.setattr(expert, 'tactical_candidates', lambda *_a, **_k: moves)
    monkeypatch.setattr(student_policy, 'get_model', lambda: object())
    monkeypatch.setattr(student_policy, 'rank_candidates', lambda *_a, **_k: moves[::-1])
    actual = expert.ordered_candidates(state, True, [4], count=6, student=True)
    assert actual == moves[:2] + moves[:7:-1]
    assert len(set(actual)) == 6 and all(move[0] == 4 for move in actual)


@pytest.mark.parametrize('limit', [1, 3, 6, 12])
def test_live_reply_search_stays_legal_bounded_and_immutable(limit):
    state = physics.new_soccer_state(mode='aivai', half_length=0)
    before = deepcopy(state)
    info = {}
    with student_policy.using_model(None):
        move = budget.get_model_move(expectimax, state, False, allowed_players=[1, 3],
                                     budget_s=10, max_simulations=limit, diagnostics=info)
    assert move[0] in (1, 3) and all(math.isfinite(x) for x in move)
    assert info['simulations'] <= limit and state == before
