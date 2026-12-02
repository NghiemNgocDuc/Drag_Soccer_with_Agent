"""Paired local matches: optional student versus an unchanged baseline policy.

Each opening is played twice with model assignments swapped, so both policies
receive the same side and first-move opportunities. Fixed kick caps replace
wall-clock match periods. Reports include capped matches and uncertainty; this
tool never activates or publishes an artifact.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import importlib
import math
from pathlib import Path
import random
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def play_game(opening, candidate_side, candidate, baseline, model, *, max_plies=80,
              budget_ms=120, max_simulations=12):
    from models import experience_policy, student_policy
    from models.search_budget import get_model_move
    from models.soccer_logic import apply_kick, normalize_kick
    state = deepcopy(opening)
    state.update(half_length=0, win_goal_limit=3)
    timings = {'candidate': [], 'baseline': []}
    counts = {'candidate': [], 'baseline': []}
    moves = []
    with experience_policy.using_model(None):
        for _ in range(max_plies):
            if state.get('game_over'):
                break
            side = state['is_player_a']
            is_candidate = side == candidate_side
            label = 'candidate' if is_candidate else 'baseline'
            info = {}
            with student_policy.using_model(model if is_candidate else None):
                started = time.perf_counter()
                move = get_model_move(candidate if is_candidate else baseline, state, side,
                    budget_s=budget_ms / 1000, max_simulations=max_simulations, diagnostics=info)
                elapsed = (time.perf_counter() - started) * 1000
            if tuple(move) != normalize_kick(state, *move, side):
                raise ValueError('Policy returned an illegal command')
            timings[label].append(elapsed)
            counts[label].append(info['simulations'])
            _, goal, *_ = apply_kick(state, *move, side)
            moves.append({'side': 'A' if side else 'B', 'policy': label,
                          'move': list(move), 'scored': goal, 'reply_depth': info.get('reply_depth', 0)})
            state['move_history'] = []
            state['snapshots'] = []
    own = state['score_a' if candidate_side else 'score_b']
    other = state['score_b' if candidate_side else 'score_a']
    return {'candidate_side': 'A' if candidate_side else 'B', 'candidate_goals': own,
            'baseline_goals': other, 'result': 'win' if own > other else 'loss' if own < other else 'draw',
            'capped': not state.get('game_over'), 'plies': len(moves), 'moves': moves,
            'decision_ms': timings, 'predictions': counts}


def latency(values):
    ordered = sorted(values)
    return {'decisions': len(values), 'p50_ms': statistics.median(ordered) if ordered else None,
            'p95_ms': ordered[math.ceil(.95 * len(ordered)) - 1] if ordered else None,
            'max_ms': max(ordered) if ordered else None}


def summarize(pairs):
    games = [game for pair in pairs for game in pair['games']]
    pair_scores = [sum({'win': 1, 'draw': .5, 'loss': 0}[game['result']] for game in pair['games']) / 2
                   for pair in pairs]
    interval = None
    if len(pair_scores) >= 20:
        rng = random.Random(2026)
        bootstrap = sorted(statistics.mean(rng.choices(pair_scores, k=len(pair_scores))) for _ in range(2000))
        interval = [bootstrap[49], bootstrap[1949]]
    return {'pairs': len(pairs), 'games': len(games),
            'wins': sum(g['result'] == 'win' for g in games),
            'draws': sum(g['result'] == 'draw' for g in games),
            'losses': sum(g['result'] == 'loss' for g in games),
            'capped_games': sum(g['capped'] for g in games),
            'score_rate': statistics.mean(pair_scores) if pair_scores else None,
            'paired_bootstrap_95_interval': interval,
            'uncertainty_note': 'Paired bootstrap score-rate interval requires at least 20 opening pairs; draws count half.',
            'latency': {label: latency([t for g in games for t in g['decision_ms'][label]])
                        for label in ('candidate', 'baseline')},
            'deployment_approved': False}


def evaluate(args):
    from tools.browser.verify_game_performance import isolated_environment
    isolated_environment()
    from models import student_policy
    from tools.training.soccer_student import make_fixture, atomic_json
    from tools.benchmarks.profile_ai import catalog
    registry = catalog()
    candidate = importlib.import_module(registry[args.candidate])
    baseline = importlib.import_module(registry[args.baseline])
    model = student_policy.load_model(args.model) if args.model else None
    # Warm imports and bounded policy setup separately from measured matches.
    from models.search_budget import get_model_move
    with student_policy.using_model(model):
        get_model_move(candidate, make_fixture(args.seed_offset), True, budget_s=0)
    with student_policy.using_model(None):
        get_model_move(baseline, make_fixture(args.seed_offset), True, budget_s=0)
    pairs = []
    for index in range(args.pairs):
        seed = args.seed_offset + index
        opening = make_fixture(seed)
        games = []
        # Alternate execution order too, reducing warmup/order bias.
        for side in ((True, False) if index % 2 == 0 else (False, True)):
            random.seed(seed)
            games.append(play_game(opening, side, candidate, baseline, model,
                max_plies=args.max_plies, budget_ms=args.budget_ms, max_simulations=args.max_simulations))
        pairs.append({'seed': seed, 'games': games})
        print(f'Completed pair {index + 1}/{args.pairs}', flush=True)
    report = {'candidate': args.candidate, 'baseline': args.baseline,
              'student_identifier': model.identifier if model else None,
              'rules': 'First to three goals; score at equal kick cap decides unfinished games.',
              'max_plies': args.max_plies, 'budget_ms': args.budget_ms,
              'max_simulations': args.max_simulations, 'seed_offset': args.seed_offset,
              'note': 'Use seeds absent from training. Small runs are integration checks, not strength evidence. No automatic promotion.',
              'summary': summarize(pairs), 'pairs': pairs}
    atomic_json(args.output, report)
    return report


def main(argv=None):
    from tools.training.soccer_student import bounded_int
    from tools.benchmarks.profile_ai import catalog
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', help='Optional student JSON; omitted compares built-in policies only')
    parser.add_argument('--candidate', choices=sorted(catalog()), default='team_coordinated')
    parser.add_argument('--baseline', choices=sorted(catalog()), default='team_coordinated')
    parser.add_argument('--pairs', type=bounded_int(1, 10000), default=20)
    parser.add_argument('--seed-offset', type=bounded_int(0, 2000000000), default=100000)
    parser.add_argument('--max-plies', type=bounded_int(2, 1000), default=80)
    parser.add_argument('--budget-ms', type=bounded_int(20, 1000), default=120)
    parser.add_argument('--max-simulations', type=bounded_int(1, 64), default=12)
    parser.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    if Path(args.output).exists():
        parser.error('Output exists; choose a new report path')
    try:
        import json
        print(json.dumps(evaluate(args)['summary'], indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError) as error:
        parser.exit(2, f'evaluate_student: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
