"""Optional, bounded candidate ordering learned from an offline soccer expert.

The student proposes an order only: it cannot create moves, score a real goal,
or replace the engine's physical verification. JSON artifacts contain a single
ReLU hidden layer and scalar linear output; there is no executable model data,
Torch dependency, network access, or per-decision filesystem polling.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import threading

SCHEMA_VERSION = 1
FEATURE_VERSION = "soccer-candidate-v1"
RULES_VERSION = "soccer-grounded-team-v1"
MAX_ARTIFACT_BYTES = 1024 * 1024
MAX_HIDDEN = 64
MAX_CANDIDATES = 64
_W, _H = 1400.0, 875.0
_ROLES = ("goalkeeper", "defender", "support", "attacker")
_GLOBAL_NAMES = (
    "ball_x", "ball_y", "ball_z", "score_lead", "own_playstyle", "opponent_playstyle",
    "ball_radius", "ball_mass", "ball_restitution", "ball_rolling", "ball_air",
    "power_cap", "team_movement", "own_manual_striker", "opponent_manual_striker",
    "own_keeper_radius_bonus", "own_keeper_rush", "opponent_keeper_radius_bonus", "opponent_keeper_rush",
)
_PLAYER_NAMES = (
    "x", "y", "size", "power", "weight", "agility",
    "goalkeeper", "defender", "support", "attacker",
    "plan_auto", "plan_hold", "plan_route", "plan_cursor", "plan_length",
    "target_x", "target_y", "home_x", "home_y", "selected",
) + tuple(f"waypoint_{i}_{axis}" for i in range(16) for axis in ("x", "y"))
FEATURE_NAMES = (_GLOBAL_NAMES
                 + tuple(f"{team}_{index}_{name}" for team in ("own", "opponent")
                         for index in range(5) for name in _PLAYER_NAMES)
                 + tuple(f"kicker_{index}" for index in range(5)) + ("angle_cos", "angle_sin", "power"))
FEATURE_COUNT = len(FEATURE_NAMES)  # 547; the feature version fixes this exact order.
_UNSET = object()
_override = ContextVar("soccer_student_model", default=_UNSET)
_load_lock = threading.Lock()
_loaded = False
_active = None
_load_error = None


def _number(value, default=0.0):
    if isinstance(value, bool):
        return default
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) else default


def _clip(value):
    return max(-1.0, min(1.0, float(value)))


def _side(side):
    if side is True or side == "A":
        return True
    if side is False or side == "B":
        return False
    raise ValueError("Expected team A/B or a boolean side")


def supported_state(state):
    """Initial student scope: ordinary five-a-side soccer boards."""
    return (isinstance(state, Mapping) and state.get("sport", "soccer") == "soccer"
            and not state.get("penalty_shootout") and not state.get("game_over")
            and state.get("game_mode", "hvai") in ("hvai", "aivai", "hvh")
            and isinstance(state.get("ball"), Mapping)
            and all(isinstance(state.get("players_" + team), (list, tuple))
                    and len(state["players_" + team]) == 5
                    and all(isinstance(player, Mapping) for player in state["players_" + team])
                    for team in ("a", "b")))


def _point(x, y, side):
    x, y = _number(x, _W / 2), _number(y, _H / 2)
    return (_clip((x if side else _W - x) / (_W / 2) - 1), _clip(y / (_H / 2) - 1))


def _board_features(state, side):
    if not supported_state(state):
        raise ValueError("Student features require regular five-a-side soccer")
    from models.custom_lineup import home_positions
    from models.player_plans import _plan, _cursor, plan_target
    from models.playstyle import playstyle_level
    from models.soccer_logic import _ball_physics, _keeper_radius_bonus, _keeper_rush_mult, team_movement_enabled
    from models.team_roles import team_roles

    ball = state["ball"]
    material = _ball_physics(state)
    lead = (_number(state.get("score_a")) - _number(state.get("score_b"))) * (1 if side else -1)
    result = [*_point(ball.get("x"), ball.get("y"), side), _clip(_number(ball.get("z")) / 100),
              _clip(lead / 5), (playstyle_level(state, side) - 3) / 2,
              (playstyle_level(state, not side) - 3) / 2,
              _clip(material["radius"] / 24), _clip(material["mass"] / 5),
              material["restitution"], _clip(material["rolling_deceleration"] / 500),
              _clip(material["air_deceleration"] / 100), _clip(_number(state.get("power_cap"), 100) / 100),
              float(team_movement_enabled(state)),
              float(state.get("game_mode") == "hvai" and side),
              float(state.get("game_mode") == "hvai" and not side),
              _clip(_keeper_radius_bonus(state, side) / 20), _clip(_keeper_rush_mult(state, side) / 2),
              _clip(_keeper_radius_bonus(state, not side) / 20), _clip(_keeper_rush_mult(state, not side) / 2)]
    for team_side in (side, not side):
        suffix = "a" if team_side else "b"
        roles = team_roles(state, team_side)
        homes = home_positions(state, suffix)
        for index, player in enumerate(state["players_" + suffix]):
            stats = player.get("stats")
            stats = stats if isinstance(stats, Mapping) else {}
            plan = _plan(state, team_side, index)
            points = plan["points"] if plan else []
            mode = plan["mode"] if plan else "auto"
            target = plan_target(state, team_side, index) or player
            values = [*_point(player.get("x"), player.get("y"), side),
                      *(_clip((_number(stats.get(name), 50) - 50) / 50)
                        for name in ("size", "power", "weight", "agility")),
                      *(float(roles[index] == role) for role in _ROLES),
                      *(float(mode == value) for value in ("auto", "hold", "route")),
                      _cursor(state, team_side, index, len(points)) / 15 if points else 0,
                      len(points) / 16, *_point(target.get("x"), target.get("y"), side),
                      *_point(*homes[index], side), 0.0]
            for waypoint in range(16):
                if waypoint < len(points):
                    point = points[waypoint]
                    world_x = (point["x"] if team_side else 1 - point["x"]) * _W
                    values.extend(_point(world_x, point["y"] * _H, side))
                else:
                    values.extend((0.0, 0.0))
            result.extend(values)
    return tuple(result)


def _candidate_features(board, side, move):
    if not isinstance(move, (list, tuple)) or len(move) != 3:
        raise ValueError("Expected a three-part candidate command")
    index, angle, power = move
    if (type(index) is not int or not 0 <= index < 5
            or type(angle) not in (int, float) or type(power) not in (int, float)
            or not math.isfinite(angle) or not math.isfinite(power) or not 0 <= power <= 100):
        raise ValueError("Student commands must be finite legal candidates")
    result = list(board)
    result[len(_GLOBAL_NAMES) + index * len(_PLAYER_NAMES) + 19] = 1.0
    radians = math.radians(angle % 360)
    # Reflection across x changes cos only; jersey order and vertical lanes stay.
    cos = math.cos(radians) * (1 if side else -1)
    sin = math.sin(radians)
    # Cardinal angles must mirror exactly despite trig's floating point residue.
    cos, sin = (round(cos, 12), round(sin, 12))
    result.extend((*(float(index == selected) for selected in range(5)), cos, sin, power / 100))
    return tuple(result)


def features(state, side, move):
    """Versioned features; full rosters/plans, no physics or future result data."""
    side = _side(side)
    return _candidate_features(_board_features(state, side), side, move)


@dataclass(frozen=True)
class StudentModel:
    weights_in: tuple
    bias_in: tuple
    weights_out: tuple
    bias_out: float
    identifier: str
    _matrix: object = field(repr=False, compare=False)
    _hidden_bias: object = field(repr=False, compare=False)
    _output_weights: object = field(repr=False, compare=False)

    @property
    def hidden_size(self):
        return len(self.bias_in)


def _parameter(value):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 32:
        raise ValueError("Student parameters must be finite numbers bounded by 32")
    return float(value)


def _vector(values, length):
    if not isinstance(values, (list, tuple)) or len(values) != length:
        raise ValueError("Student parameter dimensions do not match")
    return tuple(_parameter(value) for value in values)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate student artifact key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Student artifact must contain only finite JSON numbers")


def load_model(source):
    """Validate a JSON mapping/path and return a detached immutable snapshot.

    Architecture: relu(x @ weights_in.T + bias_in) @ weights_out + bias_out.
    Loading a model explicitly does not activate it or certify playing strength.
    """
    try:
        if isinstance(source, Mapping):
            raw = json.dumps(dict(source), allow_nan=False, separators=(",", ":")).encode("utf-8")
        else:
            with Path(source).open("rb") as handle:
                raw = handle.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw) > MAX_ARTIFACT_BYTES:
            raise ValueError("Student artifact exceeds 1 MiB")
        artifact = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        required = {"schema_version", "feature_version", "rules_version", "feature_count", "hidden_size",
                    "weights_in", "bias_in", "weights_out", "bias_out"}
        if (not isinstance(artifact, dict) or not required <= artifact.keys()
                or artifact.keys() - required - {"metadata"}):
            raise ValueError("Unknown or incomplete student artifact schema")
        if (type(artifact["schema_version"]) is not int or artifact["schema_version"] != SCHEMA_VERSION
                or artifact["feature_version"] != FEATURE_VERSION or artifact["rules_version"] != RULES_VERSION
                or type(artifact["feature_count"]) is not int or artifact["feature_count"] != FEATURE_COUNT):
            raise ValueError("Student artifact uses different features or physics rules")
        hidden = artifact["hidden_size"]
        if type(hidden) is not int or not 1 <= hidden <= MAX_HIDDEN:
            raise ValueError("Student hidden layer must have 1 to 64 units")
        rows = artifact["weights_in"]
        if not isinstance(rows, list) or len(rows) != hidden:
            raise ValueError("Student hidden matrix dimensions do not match")
        weights = tuple(_vector(row, FEATURE_COUNT) for row in rows)
        bias = _vector(artifact["bias_in"], hidden)
        output = _vector(artifact["weights_out"], hidden)
        intercept = _parameter(artifact["bias_out"])
        if "metadata" in artifact and not isinstance(artifact["metadata"], dict):
            raise ValueError("Student metadata must be a JSON object")
        # bytes-backed arrays cannot be made writeable, even via setflags().
        import numpy as np
        def immutable_array(values, shape):
            return np.frombuffer(np.asarray(values, dtype=np.float64).tobytes(), dtype=np.float64).reshape(shape)
        canonical = json.dumps({key: artifact[key] for key in sorted(required)}, sort_keys=True,
                               allow_nan=False, separators=(",", ":")).encode("utf-8")
        return StudentModel(weights, bias, output, intercept, hashlib.sha256(canonical).hexdigest(),
                            immutable_array(weights, (hidden, FEATURE_COUNT)),
                            immutable_array(bias, (hidden,)), immutable_array(output, (hidden,)))
    except (OSError, TypeError, OverflowError, RecursionError, UnicodeError) as error:
        raise ValueError("Unable to load a valid student artifact") from error


def _validated_features(values):
    if not isinstance(values, (tuple, list)) or len(values) != FEATURE_COUNT:
        raise ValueError("Student feature dimensions do not match")
    if any(type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1.000001 for value in values):
        raise ValueError("Student features must be finite and bounded")
    return values


def predict(model, values):
    """Raw scalar rank score, never an authoritative tactical/outcome value."""
    if not isinstance(model, StudentModel):
        raise ValueError("Expected a validated StudentModel")
    values = _validated_features(values)
    hidden = [max(0.0, bias + sum(w * x for w, x in zip(row, values)))
              for row, bias in zip(model.weights_in, model.bias_in)]
    return model.bias_out + sum(w * x for w, x in zip(model.weights_out, hidden))


def get_model():
    """Load the operator-selected artifact once; failure retains normal tactics."""
    override = _override.get()
    if override is not _UNSET:
        return override
    global _loaded, _active, _load_error
    if not _loaded:
        with _load_lock:
            if not _loaded:
                path = os.environ.get("SOCCER_STUDENT_MODEL")
                if path:
                    try:
                        _active = load_model(path)
                    except (ValueError, ImportError):
                        _load_error = "Invalid or unavailable student artifact; using built-in tactics"
                        logging.getLogger(__name__).warning(_load_error)
                _loaded = True
    return _active


def status():
    model = get_model()
    return {"enabled": model is not None, "identifier": model.identifier if model else None,
            "load_error": _load_error}


@contextmanager
def using_model(model):
    """Per-request or offline override; None explicitly selects the baseline."""
    if model is not None and not isinstance(model, StudentModel):
        raise ValueError("Expected a validated StudentModel or None")
    token = _override.set(model)
    try:
        yield model
    finally:
        _override.reset(token)


def rank_candidates(state, side, candidates, model=_UNSET):
    """Stable ranking of supplied moves; malformed/unsupported inputs fall back.

    The caller owns eligibility and physical verification. No candidates are
    added or removed. A batch reuses its board vector and avoids threaded BLAS.
    """
    ordered = list(candidates)
    model = get_model() if model is _UNSET else model
    if not isinstance(model, StudentModel) or not 1 < len(ordered) <= MAX_CANDIDATES or not supported_state(state):
        return ordered
    try:
        import numpy as np
        side = _side(side)
        board = _board_features(state, side)
        vectors = np.asarray([_candidate_features(board, side, move) for move in ordered], dtype=np.float64)
        hidden = np.maximum(0, np.einsum("ij,kj->ik", vectors, model._matrix, optimize=False) + model._hidden_bias)
        scores = np.einsum("ij,j->i", hidden, model._output_weights, optimize=False) + model.bias_out
        if not np.isfinite(scores).all():
            return ordered
        return [ordered[index] for index in sorted(range(len(ordered)), key=lambda index: -scores[index])]
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, ImportError):
        return ordered
