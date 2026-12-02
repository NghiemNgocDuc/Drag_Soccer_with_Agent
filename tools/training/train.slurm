#!/bin/bash
# Example: sbatch --gres=gpu:1 --cpus-per-task=4 --mem=16G --time=02:00:00 train.slurm
# Activate a cluster-supported Python/PyTorch CUDA environment before submission.
set -euo pipefail
cd "${SOCCER_REPO:?Set SOCCER_REPO to the repository checkout}"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export CUBLAS_WORKSPACE_CONFIG=:4096:8
python tools/training/soccer_student.py train \
  --data "${SOCCER_DATA:?Set SOCCER_DATA}"/shard-* \
  --backend torch --device cuda \
  --output "${SOCCER_OUTPUT:?Set SOCCER_OUTPUT to a new JSON file}" \
  --checkpoint "${SOCCER_OUTPUT}.checkpoint.json" \
  --epochs "${SOCCER_EPOCHS:-100}" --hidden-size 32
