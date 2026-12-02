"""Paired reports count capped results and keep policy assignments separate."""
from copy import deepcopy

from tools.benchmarks.evaluate_student import play_game, summarize


def test_swapped_games_keep_first_turn_and_student_on_candidate_only(monkeypatch):
    from models import search_budget, soccer_logic as physics
    from tools.training.soccer_student import make_fixture
    state = make_fixture(100000)
    before = deepcopy(state)
    candidate, baseline = object(), object()
    # The context manager is separately validated by runtime tests. Here track
    # which side actually receives the candidate rather than relying on labels.
    calls = []
    def choose(module, board, side, **kwargs):
        calls.append((module, side))
        kwargs['diagnostics'].update(simulations=0)
        return (4, 0.0, 0.0)
    monkeypatch.setattr(search_budget, 'get_model_move', choose)
    def apply(board, *_args):
        board['is_player_a'] = not board['is_player_a']
        return [], None, '', {}, None
    monkeypatch.setattr(physics, 'apply_kick', apply)
    games = [play_game(state, side, candidate, baseline, None, max_plies=2) for side in (True, False)]
    assert state == before
    assert calls == [(candidate, True), (baseline, False), (baseline, True), (candidate, False)]
    assert all(game['capped'] and game['result'] == 'draw' for game in games)
    report = summarize([{'seed': 100000, 'games': games}])
    assert report['pairs'] == 1 and report['games'] == 2 and report['draws'] == 2
    assert report['score_rate'] == .5 and report['capped_games'] == 2
    assert report['paired_bootstrap_95_interval'] is None
    assert report['deployment_approved'] is False


def test_pair_uncertainty_resamples_whole_openings():
    def game(result):
        return {'result': result, 'capped': False, 'decision_ms': {'candidate': [10], 'baseline': [20]}}
    pairs = [{'games': [game('win'), game('loss')]} for _ in range(20)]
    report = summarize(pairs)
    # Every paired opening scores exactly half, even though individual games
    # vary. Independent game resampling would give an incorrect wider interval.
    assert report['paired_bootstrap_95_interval'] == [.5, .5]
    assert report['latency']['candidate']['p95_ms'] == 10
