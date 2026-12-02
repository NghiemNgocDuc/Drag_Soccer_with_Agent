"""A learned shortlist is optional, bounded, side-symmetric, and non-executable."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
import math
import threading

import pytest

from models import student_policy as policy
from models.soccer_logic import new_soccer_state


def board():
    state = new_soccer_state(player_count=5, mode="aivai", team_movement=True)
    state["ball"].update(x=610, y=380)
    state.update(score_a=2, score_b=1, playstyle_a=5, playstyle_b=2)
    state["players_a"][2]["stats"] = {"size": 80, "power": 20, "weight": 55, "agility": 45}
    state["player_plans_a"] = [{"mode": "auto", "points": []} for _ in range(5)]
    state["player_plans_b"] = deepcopy(state["player_plans_a"])
    state["player_plans_a"][2] = {"mode": "route", "points": [{"x": .32, "y": .3}, {"x": .66, "y": .4}]}
    state["player_plan_progress_a"] = [0, 0, 1, 0, 0]
    state["player_plans_b"][3] = {"mode": "hold", "points": [{"x": .4, "y": .6}]}
    return state


def artifact():
    weights = [[0.0] * policy.FEATURE_COUNT for _ in range(2)]
    weights[0][-1], weights[1][-1] = 1.0, -1.0
    return {"schema_version": policy.SCHEMA_VERSION, "feature_version": policy.FEATURE_VERSION,
            "rules_version": policy.RULES_VERSION, "feature_count": policy.FEATURE_COUNT, "hidden_size": 2,
            "weights_in": weights, "bias_in": [0.0, 0.0], "weights_out": [1.0, -1.0], "bias_out": .1}


def mirror(state):
    result = deepcopy(state)
    result["ball"]["x"] = 1400 - state["ball"]["x"]
    for suffix, opposite in (("a", "b"), ("b", "a")):
        result["players_" + suffix] = [{**deepcopy(player), "x": 1400 - player["x"]}
                                      for player in state["players_" + opposite]]
        for key in ("score_", "playstyle_", "formation_", "custom_lineup_", "keeper_style_",
                    "player_plans_", "player_plan_progress_"):
            result.pop(key + suffix, None)
            if key + opposite in state:
                result[key + suffix] = deepcopy(state[key + opposite])
    return result


@pytest.fixture(autouse=True)
def isolated_policy(monkeypatch):
    monkeypatch.setattr(policy, "_loaded", False)
    monkeypatch.setattr(policy, "_active", None)
    monkeypatch.setattr(policy, "_load_error", None)
    monkeypatch.delenv("SOCCER_STUDENT_MODEL", raising=False)
    with policy.using_model(None):
        yield


def test_features_are_bounded_complete_and_detached():
    state = board()
    original = deepcopy(state)
    values = policy.features(state, True, (2, 30.0, 70))
    assert len(values) == len(policy.FEATURE_NAMES) == policy.FEATURE_COUNT == 547
    assert len(set(policy.FEATURE_NAMES)) == policy.FEATURE_COUNT
    assert all(math.isfinite(value) and -1 <= value <= 1 for value in values)
    assert state == original
    for key in ("players_a", "players_b"):
        modified = deepcopy(state)
        modified[key][1]["x"] += 20
        assert policy.features(modified, True, (2, 30, 70)) != values
    # Later waypoints and current progress are not discarded from features.
    for key, value in (("points", [{"x": .32, "y": .3}, {"x": .68, "y": .4}]),):
        modified = deepcopy(state)
        modified["player_plans_a"][2][key] = value
        assert policy.features(modified, True, (2, 30, 70)) != values
    modified = deepcopy(state)
    modified["player_plan_progress_a"][2] = 0
    assert policy.features(modified, True, (2, 30, 70)) != values


@pytest.mark.parametrize("angle", [0, 30, 90, 187, 270, 359.5])
def test_mirrored_teams_have_same_features_and_ranking(angle):
    state = board()
    reflected = mirror(state)
    assert policy.features(state, True, (2, angle, 75)) == pytest.approx(
        policy.features(reflected, False, (2, (180 - angle) % 360, 75)), abs=1e-12)
    model = policy.load_model(artifact())
    assert policy.predict(model, policy.features(state, True, (2, angle, 75))) == pytest.approx(
        policy.predict(model, policy.features(reflected, False, (2, (180 - angle) % 360, 75))))


def test_features_encode_roles_materials_playstyle_and_effective_plans():
    state = board()
    original = policy.features(state, True, (1, 0, 50))
    for key, value in (("ball_type", "bowling"), ("ball_size", "large"),
                       ("playstyle_b", 5), ("formation_a", "1-2-1")):
        changed = deepcopy(state)
        changed[key] = value
        # Ball preset names are shared with the engine, not invented here.
        if key == "ball_type":
            from models.soccer_logic import _MUTATOR_BALL_TYPE
            changed[key] = next(name for name in _MUTATOR_BALL_TYPE if name != "normal")
        if key == "ball_size":
            from models.soccer_logic import _BALL_SIZE
            changed[key] = next(name for name in _BALL_SIZE if name != "normal")
        assert policy.features(changed, True, (1, 0, 50)) != original
    changed = deepcopy(state)
    changed["game_mode"] = "hvai"
    changed["player_plans_a"][4] = {"mode": "hold", "points": [{"x": .6, "y": .6}]}
    before = policy.features(changed, True, (1, 0, 50))
    changed["player_plans_a"][4] = {"mode": "auto", "points": []}
    assert policy.features(changed, True, (1, 0, 50)) == before


def test_rank_only_reorders_existing_moves_and_ties_are_stable():
    state, model = board(), policy.load_model(artifact())
    candidates = [(1, 20, 30), (2, 5, 90), (3, 30, 90), (4, 0, 50)]
    original = deepcopy(state), deepcopy(candidates)
    ranked = policy.rank_candidates(state, True, candidates, model=model)
    assert ranked == [candidates[1], candidates[2], candidates[3], candidates[0]]
    assert all(any(move is original_move for original_move in candidates) for move in ranked)
    assert (state, candidates) == original
    for move in candidates:
        assert policy.predict(model, policy.features(state, True, move)) == pytest.approx(move[2] / 100 + .1)


@pytest.mark.parametrize("change", [lambda s: s.update(penalty_shootout=True),
                                  lambda s: s.update(game_over=True), lambda s: s.update(sport="basketball"),
                                  lambda s: s["players_b"].pop(), lambda s: s.update(ball=None)])
def test_unsupported_state_preserves_baseline(change):
    state = board()
    change(state)
    candidates = [(1, 0, 20), (2, 0, 90)]
    assert not policy.supported_state(state)
    assert policy.rank_candidates(state, True, candidates, model=policy.load_model(artifact())) == candidates
    with pytest.raises(ValueError):
        policy.features(state, True, candidates[0])


@pytest.mark.parametrize("move", [(7, 0, 50), (True, 0, 50), (1, math.nan, 50), (1, 0, math.inf),
                                 (1, 0, 101), (1, "10", 50), (1, 0), None])
def test_bad_command_falls_back_without_partial_reordering(move):
    candidates = [(1, 0, 20), move, (2, 0, 90)]
    assert policy.rank_candidates(board(), True, candidates, model=policy.load_model(artifact())) == candidates


def test_artifact_immutable_detached_and_roundtrips(tmp_path):
    raw = artifact()
    model = policy.load_model(raw)
    path = tmp_path / "student.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    loaded = policy.load_model(path)
    assert loaded.identifier == model.identifier
    raw["weights_in"][0][-1] = 0
    assert model.weights_in[0][-1] == 1
    with pytest.raises(FrozenInstanceError):
        model.bias_out = 7
    with pytest.raises(ValueError):
        model._matrix.setflags(write=True)
    with pytest.raises(ValueError):
        model._matrix[0, 0] = 7


@pytest.mark.parametrize("key,value", [("schema_version", True), ("feature_version", "old"),
                                      ("rules_version", "old"), ("feature_count", 3),
                                      ("hidden_size", 65), ("hidden_size", 0), ("bias_out", float("nan")),
                                      ("bias_out", float("inf")), ("bias_out", 33), ("bias_out", True),
                                      ("bias_out", "1"), ("weights_out", [1]), ("bias_in", [1]),
                                      ("weights_in", [[0] * 3] * 2), ("metadata", "incorrect"),
                                      ("unknown_code", "lambda: 1")])
def test_artifact_rejects_unsafe_or_incompatible_data(key, value):
    raw = artifact()
    raw[key] = value
    with pytest.raises(ValueError):
        policy.load_model(raw)


@pytest.mark.parametrize("raw", [b"pickle data", b'{"schema_version":1,"schema_version":1}',
                               b'{"metadata":{"score":NaN}}', b"[1,2,3]", b"x" * (1024 * 1024 + 1)],
                         ids=["non-json", "duplicate-key", "nan", "wrong-type", "oversize"])
def test_bad_artifact_files_rejected(tmp_path, raw):
    path = tmp_path / "bad.json"
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        policy.load_model(path)


def test_no_model_explicit_override_and_missing_file_preserve_baseline(monkeypatch):
    candidates = [(1, 0, 20), (2, 0, 90)]
    state = board()
    model = policy.load_model(artifact())
    with policy.using_model(model):
        assert policy.get_model() is model
        assert policy.rank_candidates(state, True, candidates) == candidates[::-1]
        assert policy.rank_candidates(state, True, candidates, model=None) == candidates
        with policy.using_model(None):
            assert policy.get_model() is None
            assert policy.rank_candidates(state, True, candidates) == candidates
        assert policy.get_model() is model
    monkeypatch.setenv("SOCCER_STUDENT_MODEL", "nonexistent-student-model.json")
    token = policy._override.set(policy._UNSET)
    try:
        assert policy.get_model() is None
        assert policy.status()["load_error"]
        assert policy.rank_candidates(state, True, candidates) == candidates
    finally:
        policy._override.reset(token)


def test_lazy_loader_reads_once_and_contexts_do_not_leak(monkeypatch, tmp_path):
    path = tmp_path / "student.json"
    path.write_text(json.dumps(artifact()), encoding="utf-8")
    monkeypatch.setenv("SOCCER_STUDENT_MODEL", str(path))
    original_loader = policy.load_model
    calls = []
    def counted(source):
        calls.append(1)
        return original_loader(source)
    monkeypatch.setattr(policy, "load_model", counted)
    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots = list(pool.map(lambda _: policy.get_model(), range(12)))
    assert len(calls) == 1
    assert all(snapshot is snapshots[0] for snapshot in snapshots)
    path.write_text("corrupted later", encoding="utf-8")
    gate = threading.Barrier(2)
    def override_worker(model):
        with policy.using_model(model):
            gate.wait(timeout=3)
            return policy.get_model()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(override_worker, snapshots[0])
        baseline = pool.submit(override_worker, None)
        assert future.result() is snapshots[0]
        assert baseline.result() is None
    token = policy._override.set(policy._UNSET)
    try:
        assert policy.get_model() is snapshots[0]
        assert len(calls) == 1
    finally:
        policy._override.reset(token)
