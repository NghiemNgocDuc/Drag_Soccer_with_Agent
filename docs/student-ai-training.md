# Offline expert/student soccer AI

The repository now implements the complete data-generation, training, export
and evaluation path. The web server uses optional small JSON weights on CPU;
PyTorch and a GPU are needed only for the optional GPU training backend.
No cluster job is submitted and no trained model is activated automatically.

## Live search

`models/expert_search.py` shares a teacher with the existing Expectimax model.
Three candidate kicks and three rounds of opponent replies fit the default
12-prediction cap. Each round evaluates every root before publishing its
selection. A deadline midway through a round preserves the previous completed
round; before any complete reply round, the best immediate physical result is
the fallback. Exact immediate goals take precedence.

Replies use `simulate_transition`, which runs one physics world and reuses the
ordinary request cache. The detached next state retains both rosters, stats,
ball, custom roles, formations, plans and progress, score/reset, turn and
first-to-goal completion. Wall-clock periods and cosmetic referee movement are
frozen for lookahead. Shootouts use the existing dedicated path. A bounded
tracker observes route progress before trajectory thinning in both live and
predicted moves, fixing visits that were previously lost between saved frames.
A2C Lite also reads the actual successor roster for its spacing evaluation.

The teacher evaluates the strongest sampled opponent reply, discounts ordinary
positional threats by 0.65, and gives an opponent scoring reply a large penalty.
This is bounded adversarial lookahead, despite the historical Expectimax name;
it is not a solved game or a probability-calibrated value function.

An optional student ranks an existing pool of legal tactical commands. Both
Team Coordinated and Expectimax retain the first two heuristic safety candidates
before adding student-ranked candidates. Physical scoring still selects the
move. Team Coordinated verifies up to six candidates with a student versus
eight without one; Expectimax keeps three roots. Other personalities keep their
existing scorers. The 120 ms deadline and 12-world cap remain unchanged.

## Local workflow

Use the existing repository Python environment and dependencies. For GPU
training, install a cluster-compatible CUDA build of PyTorch and the optional
`requirements-ai-training.txt`. The NumPy backend exercises the same portable
architecture locally without PyTorch.

```powershell
python tools/training/soccer_student.py generate --output artifacts/ai-student/data --games 1000 --positions-per-game 8 --workers 4
python tools/training/soccer_student.py train --data artifacts/ai-student/data --output artifacts/ai-student/candidate.json --backend torch --device cuda --checkpoint artifacts/ai-student/checkpoint.json
python tools/training/soccer_student.py evaluate --data artifacts/ai-student/data --model artifacts/ai-student/candidate.json --output artifacts/ai-student/holdout.json
python tools/benchmarks/evaluate_student.py --model artifacts/ai-student/candidate.json --candidate team_coordinated --baseline team_coordinated --pairs 100 --seed-offset 100000 --max-plies 80 --output artifacts/ai-student/matches.json
```

For a short CPU integration run, generate 48 games with two positions each,
eight root candidates and two replies; train with `--backend numpy --device cpu
--hidden-size 16 --epochs 40`. These settings test the plumbing and do not
constitute a competitive training corpus.

Generation runs bounded subprocesses and writes each completed seed group
atomically. `--group-timeout` bounds each child, `--workers` limits concurrency,
and `--resume` accepts only identical source/settings. Failed groups can be
retried without discarding completed groups. `--seed-offset`, `--shards` and
`--shard-index` permit disjoint datasets. Overlapping seed groups are rejected
when loading multiple shards. Model/checkpoint/report writes are atomic;
`--initial-model` warm-starts weights and explicitly restarts the optimizer.

Each generated seed varies formation, player stats, playstyle, real ball
materials and route/hold instructions, then produces a short exploratory
teacher game. Both perspectives and every position in that game share one
70/15/15 hash-based train/validation/test assignment. Candidate labels come from
exact root/reply simulations with the online learned advisor disabled.

The model is a single ReLU hidden layer (at most 64 units) with 547 versioned
features: both complete rosters and stats, role/home, all sixteen waypoints,
progress, ball materials, score/playstyle and candidate command. Training fits
a softmax distribution over teacher values. Validation chooses the checkpoint;
the test split is reported afterward. Repeated tuning must use a separate
frozen final evaluation set.

## Unity / Slurm

The supplied scripts use ordinary Slurm job arrays and a GPU allocation. Select
the account, partition, modules and CUDA/PyTorch build supported by your Unity
allocation. Activate that environment before submission. Example from a Linux
checkout:

```bash
export SOCCER_REPO="$PWD"
export SOCCER_DATA="$PWD/artifacts/ai-student/cluster-data"
export SOCCER_OUTPUT="$PWD/artifacts/ai-student/cluster-candidate.json"
export SOCCER_GAMES=1000
sbatch --array=0-7 --cpus-per-task=4 --mem=4G --time=02:00:00 tools/training/generate.slurm
# Submit training after every generation task succeeds:
sbatch --gres=gpu:1 --cpus-per-task=4 --mem=16G --time=02:00:00 tools/training/train.slurm
```

Generation arrays must be contiguous and start at zero. The global game count
is split across tasks, so eight tasks with `SOCCER_GAMES=1000` produce 1,000
groups in total. Resource amounts above are starting examples; larger corpora
need more RAM. Cluster scripts do not install packages, select a private
partition or send credentials. See the official [Slurm array documentation](https://slurm.schedmd.com/job_array.html).

## Evaluation and activation

Holdout reports expose regret relative to the teacher, goal mistakes and
agreement. They require at least four groups and sixteen samples in each held
out split, and lower regret than the immediate-physics baseline, before the
proxy gate passes. That gate is intentionally not a playing-strength claim.

The paired-match tool plays every opening twice with policy sides swapped.
Both receive the same side and first-move opportunities, deadline and prediction
cap. Matches use first-to-three goals and an equal kick cap; unfinished matches
are explicitly counted and scored by the lead at the cap. It reports W/D/L,
decision latency and a bootstrap score-rate interval over whole pairs when
there are at least twenty pairs. Use seeds absent from training and evaluate
multiple opponent styles. A four-game smoke run cannot establish strength.

After checking held-out tactics, paired matches and deployment latency, an
operator can select a model explicitly before starting/restarting Flask:

```powershell
$env:SOCCER_STUDENT_MODEL = "C:/absolute/path/to/approved-student.json"
```

Unset the variable and restart to return to the original candidate ordering.
The runtime loads once per process, uses an immutable snapshot per request,
rejects incompatible/oversized/non-finite artifacts, and falls back to ordinary
tactics on load failure. The format is bounded JSON, with no pickle or executable
model code. Loading a candidate path explicitly is an operator opt-in; neither
the CLI nor artifact metadata silently enables it. PyTorch is never imported by
live inference. `student_policy.status()` exposes the loaded identifier/error.

## Verified local run, December 2, 2026

- Full backend regression suite: 1,372 passed, four skipped. The optional
  PyTorch/CUDA backend and Slurm submission remain untested here because this
  environment has no PyTorch installation or cluster connection.
- Generated 48 seed groups and 192 mirrored positions; 140 training, 32
  validation and 20 test positions.
- Trained/exported a 16-unit NumPy model and loaded it through the live runtime.
- The candidate failed the holdout proxy gate: validation/test regret was
  1,983.94 / 997.09 versus the immediate-physics baseline's 4.24 / 56.21.
  The candidate remains disabled; more data and model work are needed.
- Four short paired integration matches produced 1 win, 2 draws and 1 loss;
  all hit the 24-kick cap. This proves the comparison path runs, not stronger
  play. Candidate/baseline p50 was 41.6 / 35.3 ms and p95 was 96.4 / 117.4 ms
  on different game trajectories, so this is not an isolated speed comparison.

Local candidate/data/reports are under `artifacts/ai-student/smoke-20261202/`
(ignored by Git). Tests cover exact successors, waypoint visits, cancellation,
completed-tier selection, legal restrictions, mirrored features, malformed
artifacts, grouped splits, export, atomic writes and paired result accounting.

The original rationale and paper links remain in
[AI speed and strength research](ai-speed-strength-research.md).
