# Faster decisions and stronger soccer AI

Research and initial measurements, 2026-11-24; verification completed 2026-11-26.

Implementation update, 2026-12-02: the successor fixes, completed reply tiers,
portable student runtime, offline training CLI and paired evaluation are now
implemented. See [the implementation and runbook](student-ai-training.md).
The research proposal below is retained as the original design rationale;
the small integration-trained candidate failed its quality gate and is disabled.

The best fit for this game is a small learned move ranker backed by a few exact
physics predictions. Expensive search supplies training examples offline;
the web server uses the trained ranker to spend its limited predictions on
promising moves. This is a proposed architecture, not a trained model or a
demonstrated win-rate improvement.

The first implemented change is an exact physics bookkeeping optimization.
It preserves decision quality in fixed-work comparisons and makes room for
future search improvements. The default 120 ms / 12-prediction limits remain.
A deadline is a ceiling: an agent can return much sooner.

## Evidence from this repository

An initial isolated profile covered Team Coordinated, High Press and Expectimax
on kickoff, attack and defense boards, mirrored for both sides: 18 cases with
five repeats each. Median decision times across the six cases per model were
38.2 ms, 28.1 ms and 104.9 ms respectively. All cases returned legal commands.
Expectimax exhausted its 12-prediction allowance on attack/defense cases.
These local fixture timings exclude imports, HTTP/storage and playback.

A separate fixed-work cProfile run covered 24 decisions and 184 physics worlds.
About 46% of cumulative decision time was attributed to `_contain_players`;
repeated shortlist generation accounted for about 3%. Profiling adds overhead,
so these figures identify work to investigate, not deployment latency.

The new interior check skips redundant clamping when a player is already
inside the pitch. Out-of-bounds repair retains the existing position and
velocity rules. This changes neither solver substeps nor collision behavior.
The reproducible benchmark alternated reference and optimized implementations
in one process. Thirty pairs per physics fixture and twenty per decision
fixture produced the following medians, including identical state-copy work:

| Local fixture | Reference | Optimized | Time reduction |
| --- | ---: | ---: | ---: |
| Five-a-side attack prediction | 10.622 ms | 9.876 ms | 7.0% |
| Five-a-side defense prediction | 6.018 ms | 5.685 ms | 5.5% |
| Eleven-a-side attack prediction | 21.953 ms | 17.839 ms | 18.7% |
| Eleven-a-side defense prediction | 24.946 ms | 22.526 ms | 9.7% |
| Five-a-side Expectimax defense, 12 predictions | 91.593 ms | 77.967 ms | 14.9% |

Every compared complete trajectory matched exactly. The decision comparison
also preserved the command, prediction count and stopping reason. It uses a
generous deadline to fix work rather than let machine load change the number
of predictions. These are local, warmed fixture measurements, not a universal
15% speedup, production endpoint timings or evidence of a higher win rate.

`search_ms` now includes fallback preparation, which previously happened before
its timer started. Endpoint `think_ms` already included that work. A reported
increase caused by this timing correction is not an added computation.

## What currently limits stronger play

| Finding | Implication |
| --- | --- |
| Expectimax constructs reply states by changing only the ball position. | Its opponent replies use old player positions even though both squads moved. |
| The outer budget ranks Expectimax's root predictions with the immediate generic evaluator. | Reply-aware choices can be discarded at cutoff; more simulations alone do not repair the selection rule. |
| A2C Lite's successor critic also retains the original roster. | Its spacing feature cannot evaluate the resulting formation correctly. |
| The first four heuristic candidates can be similar actions. | A small budget may test several variations while missing a different useful pass or player. |
| Current learned advice is a bounded linear outcome correction. | Holdout prediction error and ten mirrored physical cases are useful gates, but do not demonstrate match strength. |

These findings remain follow-up work; the speed patch does not change the
models' tactical selection rules. A correct reply-aware search needs both a
faithful successor state and a way to preserve fully evaluated root results.

## Research and application

**Expert Iteration** separates a slow planning expert from a learned policy;
the policy then guides later search. Its published experiments concern Hex.
Applying the same teacher/student loop to our exact soccer simulator is an
engineering proposal that requires its own evaluation.
[Anthony, Tian and Barber, NeurIPS 2017](https://proceedings.neurips.cc/paper_files/paper/2017/hash/d8e1344e27a5b08cdfd5d027d9b8d6de-Abstract.html).

**Policy distillation** trains a smaller policy from expert behavior. The
published Atari results support testing a compact student, not assuming that
compression will automatically improve this soccer game.
[Rusu et al., Policy Distillation](https://arxiv.org/abs/1511.06295).

Pymunk wraps a C physics engine through CFFI. Its batch API can reduce repeated
Python/C data access, but is explicitly experimental. Our profile supports
optimizing measured Python bookkeeping first. Batch access is a later
experiment with pinned compatibility and trajectory parity checks; no solver
upgrade is required for the current patch.
[Pymunk internals](https://www.pymunk.org/en/latest/advanced.html),
[batch API](https://www.pymunk.org/en/latest/pymunk.batch.html).

Quantization is optional after a student exists. ONNX Runtime documents both
possible accuracy loss and hardware-dependent overhead, so compare float32
and quantized inference on the actual server before selecting a format.
[ONNX Runtime quantization](https://onnxruntime.ai/docs/performance/model-optimizations/quantization.html).

## Proposed Unity training workflow

```mermaid
flowchart LR
    S[Soccer states and legal moves] --> T[CPU workers: stronger search]
    T --> D[Grouped training and holdout games]
    D --> G[GPU: train compact move ranker]
    G --> E[Latency and paired-match evaluation]
    E --> L[Server CPU: rank moves and verify with physics]
    L --> S
```

1. **Repair the teacher first.** Add a tested successor-state helper that retains
   final ball and both rosters, player stats, role assignments, playstyle and
   drawn-plan progress. Goal/restart, terminal and penalty states need explicit
   handling. Fast prediction thins trajectory frames, whereas plan progress
   depends on visited positions: prove cursor parity with `apply_kick`, or
   collect the required progress during simulation. Include cases where a pawn
   crosses a waypoint's arrival radius and ends outside it, multiple waypoints,
   mirrored teams, goals/reset and cancellation. Copying just endpoints is
   insufficient. Keep clocks controlled in offline evaluation.
2. **Preserve completed reply evaluations.** Keep the existing immediate legal
   fallback. Compare deeper values only within a completed, consistently scored
   root set; never compare a partially evaluated reply tree with one-step scores.
   If the deadline interrupts a batch, return the last fully completed tier.
   Nested ensemble calls must share the request budget and cancellation signal.
3. **Generate expert examples on CPU workers.** Start with a diverse root set
   across shots, passes, clearances and approaches; evaluate extra opponent
   replies for promising roots. Run independent processes with fixed seeds and
   bounded jobs. Use the exact deployed physics, varying formation, role,
   playstyle, stats, ball settings, side and drawn plans. Include multiple
   opponents and difficult states. A teacher budget such as 64 or 256 predictions
   is an experiment to compare, not a chosen live setting.
4. **Train a small candidate ranker on a GPU.** Use structured state/action
   features: mirrored coordinates, ball materials, stats, team membership,
   roles, plan targets/progress, score context, contact reach and action geometry.
   A small two-layer network is a reasonable first experiment; compare it with
   a linear baseline. Train candidate preferences and optionally a reply-aware
   value target. Keep both mirrored perspectives, related trajectories and
   every state from one game/seed group in the same data split.
5. **Deploy a bounded student.** Score a batch of legal candidates on the server
   CPU, retain tactical diversity, and verify the best few with real physics.
   Keep immediate-goal/own-goal checks, legal player constraints and the current
   fallback. Validate artifact schema, feature version and finite outputs;
   load a single immutable model snapshot per search and allow rollback.
6. **Promote only after joint evaluation.** Start at the current deadline and
   prediction cap. Compare fewer predictions and shorter deadlines only after
   the candidate proves better play. A 50-80 ms target is a hypothesis, not a
   measured promise. Benchmark the exported model at batch size one and the
   actual candidate batch size, including cold load and inference overhead.

The cluster is useful for parallel physics data generation and GPU training.
The present Pymunk search has no GPU kernel to accelerate by merely selecting a
GPU. No cluster job, training run, model download or remote inference was added
in this change. The specific cluster partition and GPU can be chosen when the
training pipeline exists.

## Evaluation required before claiming stronger play

- **Correctness:** legal finite moves, input immutability, mirrored behavior,
  player restrictions, cancellation, cache invalidation, plan progress, goals,
  penalties and prediction/execution parity. Pure speed changes should preserve
  complete trajectories and fixed-work decisions.
- **Held-out tactical outcomes:** conversion of clear chances, own goals,
  opponent scoring replies, controlled passes and emergency clears. Include
  corners, blocked shots, keeper-only reach, weak striker/strong midfielder,
  all formations and custom instructions. Label oracle regret and geometric
  progress as proxies, not win rate.
- **Paired matches:** fixed seed/opening pairs with sides and first mover
  swapped, a diverse fixed opponent pool, and identical clock/turn rules.
  Report wins/draws/losses, unfinished games and paired confidence intervals.
  Keep the test set frozen while tuning; a small showcase is insufficient.
- **Latency:** warmed and cold p50/p95/p99, CPU time, completed predictions,
  deadline overshoot and simultaneous-request behavior on deployment hardware.
  Measure search, authoritative move execution, network/storage and animation
  separately. A faster search does not shorten a four-second playback itself.

`tools/benchmarks/profile_ai.py` now retains each repeat's seed, command and
physical outcome in addition to aggregate timing and legacy summary fields.
Outcome verification happens outside the timed decision. This makes stochastic
comparisons inspectable; the tool is still a tactical diagnostic, not a match
win-rate evaluator. Goal outcomes use final physical rosters before the kickoff
reset, and timed progress logging excludes accumulated repeat history.

## Reproduction and implementation status

Run with the repository's normal Python dependencies installed:

```powershell
python tools/benchmarks/profile_ai.py --decision-mode bounded --models team_coordinated high_press expectimax --counts 5 --scenarios kickoff attack defense --sides a b --repeats 5 --output ai-profile.json
python tools/benchmarks/profile_boundary_guard.py --repeats 30 --decision-repeats 20 --output boundary-guard.json
python tools/run_tests.py tests/backend/test_ai_search_budget.py tests/backend/test_player_boundary_guard.py tests/backend/test_ai_profile.py
```

Run timings without competing benchmarks or test processes. The boundary tool
restores the current guard after each comparison and exits with failure if any
result differs. It isolates external services and does not write game state.

Verification on November 26: 383 regressions passed across physics API, drawn
plans, custom lineups, squad movement, tactical styles, AI tactics, match clock,
benchmark reporting, boundaries, search budgets, corner bumpers and five-a-side
rules. After the final reporting corrections, all eight focused benchmark tests
passed; a real CLI smoke covered two mirrored cases, four legal decisions and
four matched repeat comparisons. Higher-level search and GPU training remain
the research-backed next stage; no new trained artifact or playing-strength
improvement is claimed.
