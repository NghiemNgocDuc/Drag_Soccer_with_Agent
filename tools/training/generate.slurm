#!/bin/bash
# Set account/partition/array/resources with sbatch flags for your cluster.
# Example: sbatch --array=0-7 --cpus-per-task=4 --mem=4G --time=02:00:00 generate.slurm
set -euo pipefail
cd "${SOCCER_REPO:?Set SOCCER_REPO to the repository checkout}"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
if [[ "${SLURM_ARRAY_TASK_MIN:-0}" != 0 || "${SLURM_ARRAY_TASK_MAX:-0}" -ne $((${SLURM_ARRAY_TASK_COUNT:-1} - 1)) ]]; then
  echo "Use a contiguous zero-based array, for example --array=0-7." >&2
  exit 2
fi
python tools/training/soccer_student.py generate \
  --output "${SOCCER_DATA:?Set SOCCER_DATA}/shard-${SLURM_ARRAY_TASK_ID:-0}" \
  --games "${SOCCER_GAMES:-1000}" --seed-offset "${SOCCER_SEED_OFFSET:-0}" \
  --positions-per-game "${SOCCER_POSITIONS:-8}" \
  --workers "${SLURM_CPUS_PER_TASK:-1}" \
  --shards "${SLURM_ARRAY_TASK_COUNT:-1}" --shard-index "${SLURM_ARRAY_TASK_ID:-0}" --resume
