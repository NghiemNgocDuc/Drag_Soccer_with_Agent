"""Bounded opponent-aware planning with exact full-squad successors."""
from __future__ import annotations

import sys

from models.search_budget import current_search, get_model_move

MODEL_NAME = 'Expectimax'
DESCRIPTION = 'Checks full-team outcomes and opponent replies within a shared search budget.'


def get_ai_move(state, is_player_a):
    if current_search() is None:
        return get_model_move(sys.modules[__name__], state, is_player_a)
    if state.get('penalty_shootout') or state.get('game_over') or state.get('match_started') is False:
        from models.team_coordinated import get_ai_move as one_ply
        return one_ply(state, is_player_a)
    from models.expert_search import choose_reply_aware
    return choose_reply_aware(state, is_player_a)
