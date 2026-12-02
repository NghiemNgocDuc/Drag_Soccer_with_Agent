"""Exact root successors and complete opponent-reply tiers for soccer search.

The offline teacher and live Expectimax share this evaluator. A reply tier is
published only after every root has received the same reply opportunity; a
cutoff never compares an unfinished tree with a completed one.
"""
from __future__ import annotations

import math

from models.search_budget import current_search
from models.tactics import evaluate_outcome, tactical_candidates

REPLY_DISCOUNT = 0.65


def ordered_candidates(state, side, allowed_players=None, *, count=8, student=False):
    """Keep two tactical seeds, then use the student to prioritize the pool."""
    count = max(1, min(32, int(count)))
    if student:
        from models.student_policy import get_model, rank_candidates, supported_state
        model = get_model()
        if model is not None and supported_state(state):
            pool = tactical_candidates(state, side, allowed_players, max_candidates=max(12, count))
            ranked = rank_candidates(state, side, pool, model=model)
            result = list(pool[:min(2, count)])
            result.extend(move for move in ranked if move not in result)
            return result[:count]
    return tactical_candidates(state, side, allowed_players, max_candidates=count)


def _rank(records):
    return sorted(records, key=lambda row: (-row['value'], row['baseline_rank']))


def _public(records):
    return [{key: value for key, value in row.items() if not key.startswith('_')}
            for row in _rank(records)]


def rank_root_moves(state, side, max_candidates=12, reply_candidates=3,
                    allowed_players=None, *, candidates=None, on_tier=None):
    """Return completed root values; clocks are frozen in detached successors.

    Offline callers should disable the online experience advisor for stable
    labels. With a current search, all worlds share its deadline/count and
    cancellation. ``on_tier`` receives only complete, independently copied
    records. Goals stop at the root; goal resets are never evaluated as replies.
    """
    from models.soccer_logic import simulate_kick, simulate_transition

    if state.get('penalty_shootout') or state.get('game_over') or state.get('match_started') is False:
        raise ValueError('Reply search requires an active regular soccer state')
    root_count = max(1, min(32, int(max_candidates)))
    roots = (tactical_candidates(state, side, allowed_players, max_candidates=root_count)
             if candidates is None else list(candidates)[:root_count])
    reply_count = max(0, min(8, int(reply_candidates)))
    records = []
    target = 'A' if side else 'B'
    for index, move in enumerate(roots):
        trajectory, scored, successor = simulate_transition(state, *move, side)
        immediate = evaluate_outcome(state, side, move, trajectory, scored)
        records.append(dict(move=tuple(move), immediate_value=immediate, value=immediate,
                            reply_value=0.0, replies_evaluated=0, baseline_rank=index,
                            scored=scored, _successor=successor, _reply_moves=None))
    if not records:
        raise ValueError('Teacher requires at least one root candidate')
    if on_tier is not None:
        on_tier(_public(records), 0)
    if any(row['scored'] == target for row in records):
        return _public(records)
    for tier in range(reply_count):
        pending = []
        for row in records:
            updated = dict(row)
            successor = row['_successor']
            if row['scored'] is None and not successor.get('game_over'):
                if row['_reply_moves'] is None:
                    updated['_reply_moves'] = tactical_candidates(
                        successor, not side, max_candidates=reply_count)
                reply_moves = updated['_reply_moves']
                if tier < len(reply_moves):
                    reply = reply_moves[tier]
                    trajectory, scored = simulate_kick(successor, *reply, not side)
                    threat = evaluate_outcome(successor, not side, reply, trajectory, scored)
                    updated['reply_value'] = max(row['reply_value'], threat)
                    updated['replies_evaluated'] += 1
                    penalty = 9000.0 if updated['reply_value'] >= 10000 else REPLY_DISCOUNT * updated['reply_value']
                    updated['value'] = row['immediate_value'] - penalty
            if not math.isfinite(updated['value']):
                raise ValueError('Non-finite teacher value')
            pending.append(updated)
        records = pending
        if on_tier is not None:
            on_tier(_public(records), tier + 1)
    return _public(records)


def choose_reply_aware(state, side):
    """Three roots and up to three reply tiers fit the default 12 worlds."""
    search = current_search()
    allowed = search.allowed if search is not None and search.side == side else None
    candidates = ordered_candidates(state, side, allowed, count=3, student=True)

    def publish(records, depth):
        if search is not None and search.owner == 'models.expectimax':
            search.complete_tier(state, side, records, depth)

    rows = rank_root_moves(state, side, max_candidates=3, reply_candidates=3,
                           allowed_players=allowed, candidates=candidates, on_tier=publish)
    return rows[0]['move']
