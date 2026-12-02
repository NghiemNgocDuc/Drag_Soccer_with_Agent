"""Generate detached expert examples and train a small, portable move ranker.

No network service, production game, or live model is modified. Physics runs in
bounded CPU subprocesses; only the optional training stage imports PyTorch.
Run ``python tools/training/soccer_student.py --help`` for the three stages.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DATA_VERSION = 1
GENERATOR_VERSION = "soccer-seed-v1"
PREFIX = "SOCCER_GROUP "
QUALITY_NOTE = "Held-out teacher-ranking proxies, not measured match win rate. No automatic promotion."


def atomic_json(path, value):
    """Replace one complete artifact on the same filesystem, never partial JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, allow_nan=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def split_for(group_id):
    """A seed, its mirrors and every subsequent position always travel together."""
    bucket = int.from_bytes(hashlib.sha256(("split-v1:" + group_id).encode()).digest()[:8], "big") % 100
    return "train" if bucket < 70 else "validation" if bucket < 85 else "test"


def source_digest():
    digest = hashlib.sha256()
    for path in sorted((ROOT / "models").glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    digest.update(Path(__file__).read_bytes())
    return digest.hexdigest()


def mirror_state(state):
    """Swap teams and mirror world x; authored plans are already team-relative."""
    mirror = copy.deepcopy(state)
    for key in state:
        if key.endswith("_a") and key[:-2] + "_b" in state:
            other = key[:-2] + "_b"
            mirror[key], mirror[other] = copy.deepcopy(state[other]), copy.deepcopy(state[key])
    for key in ("players_a", "players_b"):
        for player in mirror[key]:
            player["x"] = 1400.0 - player["x"]
    mirror["ball"]["x"] = 1400.0 - state["ball"]["x"]
    mirror["referee"]["x"] = 1400.0 - state["referee"]["x"]
    mirror["is_player_a"] = not state["is_player_a"]
    for key in ("first_kicker", "winner"):
        if state.get(key) in ("A", "B"):
            mirror[key] = "B" if state[key] == "A" else "A"
    return mirror


def make_fixture(seed):
    """Diverse legal materials/teams plus fixed families of difficult positions."""
    from models.soccer_logic import new_soccer_state, inject_player_stats
    from models.formations import FORMATIONS_5
    rng = random.Random(seed)
    formations = list(FORMATIONS_5)
    state = new_soccer_state(mode="aivai", player_count=5, half_length=0,
                             team_movement=True, referee_name="Offline teacher",
                             formation_a=rng.choice(formations), formation_b=rng.choice(formations))
    teams = []
    for _ in range(2):
        squad = []
        for _ in range(5):
            stats = [50] * 4
            for _ in range(24):
                source, target = rng.sample(range(4), 2)
                amount = min(rng.randrange(1, 11), stats[source], 100 - stats[target])
                stats[source] -= amount
                stats[target] += amount
            squad.append(dict(zip(("size", "power", "weight", "agility"), stats)))
        teams.append(squad)
    inject_player_stats(state, *teams)
    for side in ("a", "b"):
        state["playstyle_" + side] = rng.randrange(1, 6)
        plans = [{"mode": "auto", "points": []} for _ in range(5)]
        if seed % 3 != 0:
            plans[2] = {"mode": "hold", "points": [{"x": .28, "y": .7}]}
            plans[3] = {"mode": "route", "points": [{"x": .45, "y": .3}, {"x": .7, "y": .4}]}
        state["player_plans_" + side] = plans
        state["player_plan_progress_" + side] = [0] * 5
    state["ball_type"] = rng.choice(("normal", "normal", "puck", "beach"))
    state["ball_size"] = rng.choice(("normal", "small", "large"))
    state["ball_bounciness"] = rng.choice(("normal", "normal", "high"))
    kind = seed % 5
    if kind == 1:
        x, y = 1160.0, rng.uniform(360, 510)
        state["players_a"][4].update(x=x - 70, y=y)
        state["players_b"][0].update(y=520.0)
    elif kind == 2:
        x, y = 180.0, rng.uniform(350, 530)
        state["players_a"][1].update(x=x - 65, y=y)
        state["players_b"][4].update(x=x + 105, y=y + 50)
    elif kind == 3:
        x, y = 600.0, rng.uniform(380, 490)
        state["players_a"][3].update(x=x - 65, y=y)
        state["players_a"][4].update(x=870.0, y=230.0)
        state["players_b"][4].update(x=x + 130, y=y)
    elif kind == 4:
        x, y = 45.0, 50.0
        state["players_a"][1].update(x=110.0, y=95.0)
    else:
        x, y = 700.0, 437.5
    state["ball"].update(x=x, y=y, z=0.0)
    state["start_time"] = state["turn_start_time"] = 0.0
    if seed % 2:
        state = mirror_state(state)
    return state


def generate_group(seed, positions, root_candidates, reply_candidates):
    from models import student_policy as student
    from models import experience_policy
    from models.expert_search import rank_root_moves
    from models.soccer_logic import apply_kick
    state = make_fixture(seed)
    group_id = f"{GENERATOR_VERSION}:{seed}"
    rng = random.Random(seed ^ 0x5A17)
    rows = []
    with experience_policy.using_model(None), student.using_model(None):
        for ply in range(positions):
            if state.get("game_over"):
                break
            original_ranked = None
            for mirrored in (False, True):
                board = mirror_state(state) if mirrored else state
                side = board["is_player_a"]
                ranked = rank_root_moves(board, side, max_candidates=root_candidates,
                                         reply_candidates=reply_candidates)
                if not ranked:
                    raise ValueError("Teacher returned no completed candidates")
                if not mirrored:
                    original_ranked = ranked
                rows.append({"schema_version": DATA_VERSION, "feature_version": student.FEATURE_VERSION,
                             "rules_version": student.RULES_VERSION, "feature_count": student.FEATURE_COUNT,
                             "group_id": group_id, "sample_id": f"{group_id}:{ply}:{int(mirrored)}",
                             "seed": seed, "ply": ply, "side": "A" if side else "B", "mirrored": mirrored,
                             "candidates": [{"move": list(record["move"]),
                                             "features": list(student.features(board, side, record["move"])),
                                             "value": float(record["value"]),
                                             "immediate_value": float(record["immediate_value"]),
                                             "baseline_rank": int(record["baseline_rank"]),
                                             "scored": record.get("scored")}
                                            for record in ranked]})
            # Mostly expert self-play, with seeded top-three exploration for coverage.
            selected = original_ranked[0] if rng.random() < .8 else rng.choice(original_ranked[:3])
            apply_kick(state, *selected["move"], state["is_player_a"])
            state["move_history"] = []
            state["snapshots"] = []
            state["start_time"] = state["turn_start_time"] = 0.0
    return {"group_id": group_id, "rows": rows}


def _worker(args):
    from tools.browser.verify_game_performance import isolated_environment
    isolated_environment()
    os.environ.pop("SOCCER_STUDENT_MODEL", None)
    result = generate_group(args.seed, args.positions_per_game, args.root_candidates, args.reply_candidates)
    print(PREFIX + json.dumps(result, allow_nan=False, separators=(",", ":")))
    return 0


def run_group_process(seed, args):
    command = [sys.executable, str(Path(__file__).resolve()), "_worker", "--seed", str(seed),
               "--positions-per-game", str(args.positions_per_game), "--root-candidates", str(args.root_candidates),
               "--reply-candidates", str(args.reply_candidates)]
    completed = subprocess.run(command, cwd=ROOT, text=True, encoding="utf-8", capture_output=True,
                               timeout=args.group_timeout, check=True)
    lines = [line[len(PREFIX):] for line in completed.stdout.splitlines() if line.startswith(PREFIX)]
    if len(lines) != 1:
        raise ValueError(f"Group {seed} did not produce one complete result")
    return json.loads(lines[0])


def generate(args):
    from models import student_policy as student
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    manifest = {"schema_version": DATA_VERSION, "generator_version": GENERATOR_VERSION,
                "feature_version": student.FEATURE_VERSION, "rules_version": student.RULES_VERSION,
                "feature_count": student.FEATURE_COUNT, "source_digest": source_digest(),
                "games": args.games, "seed_offset": args.seed_offset,
                "positions_per_game": args.positions_per_game, "root_candidates": args.root_candidates,
                "reply_candidates": args.reply_candidates, "shards": args.shards, "shard_index": args.shard_index}
    manifest_path = output / "manifest.json"
    if manifest_path.exists():
        if not args.resume or json.loads(manifest_path.read_text(encoding="utf-8")) != manifest:
            raise ValueError("Output already exists: use --resume with exactly the same generation settings and source")
    else:
        if any(output.iterdir()):
            raise ValueError("New dataset output must be an empty directory")
        atomic_json(manifest_path, manifest)
    seeds = [args.seed_offset + index for index in range(args.games) if index % args.shards == args.shard_index]
    pending = []
    skipped = 0
    for seed in seeds:
        path = output / f"group-{seed:012d}.json"
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            validate_group(existing)
            if existing["group_id"] != f"{GENERATOR_VERSION}:{seed}":
                raise ValueError(f"Wrong group identity in {path}")
            skipped += 1
        else:
            pending.append(seed)
    completed = 0
    iterator = iter(pending)
    # Only workers active jobs are submitted; each child has a hard wall timeout.
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        active = {}
        for seed in list(next(iterator, None) for _ in range(args.workers)):
            if seed is not None:
                active[pool.submit(run_group_process, seed, args)] = seed
        while active:
            done, _ = concurrent.futures.wait(active, return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                seed = active.pop(future)
                group = future.result()
                validate_group(group)
                atomic_json(output / f"group-{seed:012d}.json", group)
                completed += 1
                print(json.dumps({"completed_groups": completed, "resumed_groups": skipped, "seed": seed}), flush=True)
                next_seed = next(iterator, None)
                if next_seed is not None:
                    active[pool.submit(run_group_process, next_seed, args)] = next_seed
    return {"generated_groups": completed, "resumed_groups": skipped, "output": str(output), "quality_note": QUALITY_NOTE}


def validate_group(group):
    from models import student_policy as student
    if not isinstance(group, dict) or not isinstance(group.get("group_id"), str):
        raise ValueError("Invalid group")
    rows = group.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ValueError("A group must contain 1..128 position rows")
    seen = set()
    for row in rows:
        if (row.get("schema_version") != DATA_VERSION or row.get("feature_version") != student.FEATURE_VERSION
                or row.get("rules_version") != student.RULES_VERSION or row.get("feature_count") != student.FEATURE_COUNT
                or row.get("group_id") != group["group_id"] or row.get("side") not in ("A", "B")):
            raise ValueError("Dataset schema, feature version, rules or group mismatch")
        if not isinstance(row.get("sample_id"), str) or row["sample_id"] in seen:
            raise ValueError("Missing or duplicate sample identity")
        seen.add(row["sample_id"])
        candidates = row.get("candidates")
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 32:
            raise ValueError("A position needs 1..32 candidates")
        ranks = set()
        for candidate in candidates:
            move = candidate.get("move")
            if (not isinstance(move, list) or len(move) != 3 or type(move[0]) is not int
                    or not 0 <= move[0] < 5
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in move[1:])
                    or not 0 <= move[1] < 360 or not 0 <= move[2] <= 100):
                raise ValueError("Invalid candidate command")
            features = candidate.get("features")
            if (not isinstance(features, list) or len(features) != student.FEATURE_COUNT
                    or any(type(x) not in (int, float) or not math.isfinite(x) or abs(x) > 1.000001 for x in features)):
                raise ValueError("Invalid candidate features")
            for name in ("value", "immediate_value"):
                value = candidate.get(name)
                if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1000000:
                    raise ValueError("Invalid teacher value")
            rank = candidate.get("baseline_rank")
            if type(rank) is not int or not 0 <= rank < 32 or rank in ranks:
                raise ValueError("Invalid or repeated baseline rank")
            ranks.add(rank)
            if candidate.get("scored") not in (None, "A", "B"):
                raise ValueError("Invalid goal label")
    return group


def load_dataset(paths, max_samples=100000):
    """Reject overlapping shards; silently duplicating a seed biases evaluation."""
    partitions = {"train": [], "validation": [], "test": []}
    groups = set()
    count = 0
    digest = hashlib.sha256()
    files = []
    for value in paths:
        path = Path(value)
        files.extend(sorted(path.glob("group-*.json")) if path.is_dir() else [path])
    for path in sorted(files):
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("Group file exceeds 64 MiB")
        raw = path.read_bytes()
        group = validate_group(json.loads(raw))
        group_id = group["group_id"]
        if group_id in groups:
            raise ValueError(f"Duplicate seed group {group_id}; do not overlap shards")
        groups.add(group_id)
        count += len(group["rows"])
        if count > max_samples:
            raise ValueError("Dataset exceeds --max-samples; use deliberate non-overlapping shards")
        digest.update(hashlib.sha256(raw).digest())
        partitions[split_for(group_id)].extend(group["rows"])
    if not groups:
        raise ValueError("No group files found")
    return partitions, digest.hexdigest()


def ranking_metrics(rows, model):
    from models import student_policy as student
    regrets, tactical, immediate, matches = [], [], [], []
    own_goals = baseline_own_goals = 0
    for row in rows:
        candidates = row["candidates"]
        # Original baseline order resolves exact student ties conservatively.
        candidates = sorted(candidates, key=lambda candidate: candidate["baseline_rank"])
        scores = [student.predict(model, candidate["features"]) for candidate in candidates]
        chosen = max(range(len(candidates)), key=scores.__getitem__)
        values = [candidate["value"] for candidate in candidates]
        best = max(values)
        baseline = max(range(len(candidates)), key=lambda index: candidates[index]["immediate_value"])
        regrets.append(best - values[chosen])
        tactical.append(best - values[0])
        immediate.append(best - values[baseline])
        matches.append(values[chosen] >= best - 1e-8)
        opponent = "B" if row["side"] == "A" else "A"
        own_goals += candidates[chosen].get("scored") == opponent
        baseline_own_goals += candidates[baseline].get("scored") == opponent
    average = lambda values: sum(values) / len(values) if values else None
    return {"samples": len(rows), "groups": len({row["group_id"] for row in rows}),
            "mean_teacher_regret": average(regrets), "top_value_agreement": average(matches),
            "first_tactical_candidate_regret": average(tactical),
            "best_immediate_physics_regret": average(immediate),
            "selected_own_goals": own_goals, "immediate_baseline_own_goals": baseline_own_goals}


def evaluation_report(partitions, model):
    results = {name: ranking_metrics(rows, model) for name, rows in partitions.items() if name != "train"}
    test = results["test"]
    val = results["validation"]
    enough = all(row["groups"] >= 4 and row["samples"] >= 16 for row in (test, val))
    improved = all(row["samples"] and row["mean_teacher_regret"] < row["best_immediate_physics_regret"] - 1e-6
                   and row["selected_own_goals"] <= row["immediate_baseline_own_goals"] for row in (test, val))
    return {"evaluation": "whole-seed-teacher-ranking-v1", "partitions": results,
            "proxy_gate_passed": bool(enough and improved), "sufficient_holdout": enough,
            "deployment_approved": False, "quality_note": QUALITY_NOTE}


def _arrays(rows, temperature):
    import numpy as np
    from models import student_policy as student
    width = max(len(row["candidates"]) for row in rows)
    x = np.zeros((len(rows), width, student.FEATURE_COUNT), dtype=np.float32)
    targets = np.zeros((len(rows), width), dtype=np.float32)
    mask = np.zeros((len(rows), width), dtype=bool)
    for index, row in enumerate(rows):
        candidates = sorted(row["candidates"], key=lambda candidate: candidate["baseline_rank"])
        length = len(candidates)
        x[index, :length] = [candidate["features"] for candidate in candidates]
        values = np.asarray([candidate["value"] for candidate in candidates], dtype=np.float64)
        weights = np.exp(np.clip((values - values.max()) / temperature, -30, 0))
        targets[index, :length] = weights / weights.sum()
        mask[index, :length] = True
    return x, targets, mask


def _artifact(w1, b1, w2, b2, metadata=None):
    from models import student_policy as student
    artifact = {"schema_version": student.SCHEMA_VERSION, "feature_version": student.FEATURE_VERSION,
                "rules_version": student.RULES_VERSION, "feature_count": student.FEATURE_COUNT,
                "hidden_size": len(b1), "weights_in": w1.tolist(), "bias_in": b1.tolist(),
                "weights_out": w2.tolist(), "bias_out": float(b2), "metadata": metadata or {}}
    student.load_model(artifact)
    return artifact


def train_arrays(partitions, args, dataset_digest):
    import numpy as np
    from models import student_policy as student
    if not partitions["train"] or not partitions["validation"] or not partitions["test"]:
        raise ValueError("Train, validation and test each need complete seed groups; generate more games")
    rng = np.random.default_rng(args.seed)
    x, target, mask = _arrays(partitions["train"], args.temperature)
    if args.initial_model:
        initial = json.loads(Path(args.initial_model).read_text(encoding="utf-8"))
        student.load_model(initial)
        if initial["hidden_size"] != args.hidden_size:
            raise ValueError("Initial model hidden size does not match --hidden-size")
        params = [np.asarray(initial[key], dtype=np.float32) for key in
                  ("weights_in", "bias_in", "weights_out", "bias_out")]
    else:
        params = [rng.normal(0, math.sqrt(2 / student.FEATURE_COUNT), (args.hidden_size, student.FEATURE_COUNT)).astype(np.float32),
                  np.zeros(args.hidden_size, dtype=np.float32),
                  rng.normal(0, .1, args.hidden_size).astype(np.float32), np.array(0., dtype=np.float32)]
    backend = args.backend
    actual_device = "cpu"
    if backend == "torch":
        try:
            import torch
        except ImportError as exc:
            raise ValueError("PyTorch is optional: install requirements-ai-training.txt or use --backend numpy --device cpu") from exc
        actual_device = ("cuda" if torch.cuda.is_available() else "cpu") if args.device == "auto" else args.device
        if actual_device.startswith("cuda") and not torch.cuda.is_available():
            raise ValueError("CUDA was requested but PyTorch cannot access a GPU")
        torch.manual_seed(args.seed)
        torch.set_num_threads(1)
        if actual_device.startswith("cuda"):
            torch.cuda.manual_seed_all(args.seed)
        torch.use_deterministic_algorithms(True, warn_only=True)
        tensors = [torch.nn.Parameter(torch.tensor(value, device=actual_device)) for value in params]
        optimizer = torch.optim.Adam(tensors, lr=args.learning_rate)
    elif args.device not in ("cpu", "auto"):
        raise ValueError("The numpy smoke backend only supports CPU")
    moments = [np.zeros_like(value) for value in params]
    variances = [np.zeros_like(value) for value in params]
    steps, best_regret, best, best_epoch, stale = 0, float("inf"), None, 0, 0
    history = []
    for epoch in range(1, args.epochs + 1):
        order = rng.permutation(len(x))
        for start in range(0, len(x), args.batch_size):
            indexes = order[start:start + args.batch_size]
            bx, bt, bm = x[indexes], target[indexes], mask[indexes]
            if backend == "torch":
                tx = torch.as_tensor(bx, device=actual_device)
                tt = torch.as_tensor(bt, device=actual_device)
                tm = torch.as_tensor(bm, device=actual_device)
                w1, b1, w2, b2 = tensors
                logits = (torch.relu(tx @ w1.T + b1) @ w2 + b2).masked_fill(~tm, -1e9)
                loss = -(tt * torch.log_softmax(logits, dim=1)).sum(dim=1).mean()
                optimizer.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(tensors, 10.)
                optimizer.step()
                with torch.no_grad():
                    for tensor in tensors:
                        tensor.clamp_(-32, 32)
            else:
                w1, b1, w2, b2 = params
                hidden_pre = bx @ w1.T + b1
                hidden = np.maximum(hidden_pre, 0)
                logits = hidden @ w2 + b2
                logits = np.where(bm, logits, -1e9)
                probabilities = np.exp(logits - logits.max(axis=1, keepdims=True)) * bm
                probabilities /= probabilities.sum(axis=1, keepdims=True)
                derivative = (probabilities - bt) / len(indexes)
                dh = derivative[:, :, None] * w2 * (hidden_pre > 0)
                gradients = [np.einsum("bch,bcf->hf", dh, bx), dh.sum(axis=(0, 1)),
                             np.einsum("bc,bch->h", derivative, hidden), np.array(derivative.sum(), dtype=np.float32)]
                norm = math.sqrt(sum(float((gradient * gradient).sum()) for gradient in gradients))
                steps += 1
                for index, gradient in enumerate(gradients):
                    gradient *= min(1., 10. / max(norm, 1e-12))
                    moments[index] = .9 * moments[index] + .1 * gradient
                    variances[index] = .999 * variances[index] + .001 * gradient * gradient
                    params[index] -= args.learning_rate * (moments[index] / (1 - .9 ** steps)) / (np.sqrt(variances[index] / (1 - .999 ** steps)) + 1e-8)
                    np.clip(params[index], -32, 32, out=params[index])
        if backend == "torch":
            params = [tensor.detach().cpu().numpy().copy() for tensor in tensors]
        current = _artifact(*params)
        metrics = ranking_metrics(partitions["validation"], student.load_model(current))
        regret = metrics["mean_teacher_regret"]
        history.append({"epoch": epoch, "validation_regret": regret})
        if regret < best_regret - 1e-8:
            best_regret, best, best_epoch, stale = regret, current, epoch, 0
            if args.checkpoint:
                atomic_json(args.checkpoint, {**current, "metadata": {"checkpoint": True, "epoch": epoch,
                            "dataset_digest": dataset_digest, "deployment_approved": False}})
        else:
            stale += 1
        if not args.quiet:
            print(json.dumps(history[-1]), flush=True)
        if stale >= args.patience:
            break
    best["metadata"] = {"backend": backend, "device": actual_device, "seed": args.seed, "best_epoch": best_epoch,
                        "epochs_completed": len(history), "dataset_digest": dataset_digest,
                        "training_groups": len({row["group_id"] for row in partitions["train"]}),
                        "training_samples": len(partitions["train"]), "temperature": args.temperature,
                        "deployment_approved": False, "quality_note": QUALITY_NOTE}
    model = student.load_model(best)
    report = evaluation_report(partitions, model)
    report.update(training=best["metadata"], history=history)
    return best, report


def train(args):
    if Path(args.output).exists() and not args.overwrite:
        raise ValueError("Output model exists; use a new output or explicit --overwrite")
    partitions, digest = load_dataset(args.data, args.max_samples)
    artifact, report = train_arrays(partitions, args, digest)
    atomic_json(args.output, artifact)
    atomic_json(args.report or str(args.output) + ".report.json", report)
    return report


def evaluate(args):
    from models import student_policy as student
    partitions, digest = load_dataset(args.data, args.max_samples)
    report = evaluation_report(partitions, student.load_model(args.model))
    report["dataset_digest"] = digest
    report["artifact_sha256"] = hashlib.sha256(Path(args.model).read_bytes()).hexdigest()
    if args.output:
        atomic_json(args.output, report)
    return report


def bounded_int(low, high):
    def parse(value):
        number = int(value)
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"Expected {low}..{high}")
        return number
    return parse


def finite_float(low, high):
    def parse(value):
        number = float(value)
        if not math.isfinite(number) or not low <= number <= high:
            raise argparse.ArgumentTypeError(f"Expected finite {low}..{high}")
        return number
    return parse


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    sub = command.add_subparsers(dest="command", required=True)
    generation = sub.add_parser("generate", help="CPU physics teacher data; output is one directory per shard")
    generation.add_argument("--output", required=True)
    generation.add_argument("--games", type=bounded_int(1, 100000), default=100)
    generation.add_argument("--seed-offset", type=bounded_int(0, 2000000000), default=0)
    generation.add_argument("--workers", type=bounded_int(1, 32), default=1)
    generation.add_argument("--shards", type=bounded_int(1, 4096), default=1)
    generation.add_argument("--shard-index", type=bounded_int(0, 4095), default=0)
    generation.add_argument("--group-timeout", type=bounded_int(1, 3600), default=120)
    generation.add_argument("--resume", action="store_true")
    worker = sub.add_parser("_worker", help=argparse.SUPPRESS)
    worker.add_argument("--seed", type=bounded_int(0, 2100000000), required=True)
    for target in (generation, worker):
        target.add_argument("--positions-per-game", type=bounded_int(1, 64), default=8)
        target.add_argument("--root-candidates", type=bounded_int(2, 32), default=12)
        target.add_argument("--reply-candidates", type=bounded_int(1, 8), default=3)
    training = sub.add_parser("train", help="Fit on training groups, select on validation, report untouched test")
    training.add_argument("--data", nargs="+", required=True)
    training.add_argument("--output", required=True)
    training.add_argument("--report")
    training.add_argument("--backend", choices=("torch", "numpy"), default="torch")
    training.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda"))
    training.add_argument("--hidden-size", type=bounded_int(1, 64), default=32)
    training.add_argument("--epochs", type=bounded_int(1, 10000), default=100)
    training.add_argument("--batch-size", type=bounded_int(1, 1024), default=64)
    training.add_argument("--learning-rate", type=finite_float(.000001, .1), default=.003)
    training.add_argument("--temperature", type=finite_float(1, 10000), default=100.)
    training.add_argument("--patience", type=bounded_int(1, 1000), default=12)
    training.add_argument("--seed", type=bounded_int(0, 2000000000), default=2026)
    training.add_argument("--initial-model", help="Warm-start weights; optimizer and epoch count restart")
    training.add_argument("--checkpoint", help="Atomically save best validation weights after improvements")
    training.add_argument("--overwrite", action="store_true")
    training.add_argument("--quiet", action="store_true")
    evaluation = sub.add_parser("evaluate", help="Report holdout ranking proxies without promoting a model")
    evaluation.add_argument("--data", nargs="+", required=True)
    evaluation.add_argument("--model", required=True)
    evaluation.add_argument("--output")
    for target in (training, evaluation):
        target.add_argument("--max-samples", type=bounded_int(1, 1000000), default=100000)
    return command


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "generate" and args.shard_index >= args.shards:
        parser().error("--shard-index must be smaller than --shards")
    try:
        if args.command == "_worker":
            return _worker(args)
        result = {"generate": generate, "train": train, "evaluate": evaluate}[args.command](args)
        print(json.dumps(result, allow_nan=False, indent=2))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"soccer_student: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
