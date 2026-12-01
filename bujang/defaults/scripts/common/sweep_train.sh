#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# A branch of the sweep in sweep_pipeline.json: the same script three times, one learning rate and
# batch size each.
#
# Shows:
#   - one script, several steps: the "env" of each step in the pipeline JSON sets LR and
#     BATCH_SIZE, the branches run side by side once sweep_prepare.sh succeeded.
#   - a failing branch (LR=0 in the "env" of the step: the learning rate must be positive): its
#     own followers (sweep_eval.sh) and the final report never start, the other branches still
#     run to the end.
#
# Change: the arguments (LR, BATCH_SIZE, WORK_ROOT) and the commands (the training itself).

# ---- Arguments
# work folder of the runs, relative to $HOME or absolute, shared with the compute nodes (same in every sweep_*.sh)
export WORK_ROOT=scratch/bujang-work
# learning rate of this branch, positive (set per step by "env" in sweep_pipeline.json)
export LR=0.1
# samples per batch of this branch (set per step by "env" in sweep_pipeline.json)
export BATCH_SIZE=64

# {START}
set -euo pipefail

# ---- Script
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$HOME/$WORK_ROOT
WORK="$WORK_ROOT/${BUJANG_PIPELINE_ID:?run this script as a pipeline step}"

if ! awk -v lr="$LR" 'BEGIN { exit !(lr > 0) }'; then
    echo "error: the learning rate must be positive, got LR=$LR" >&2
    exit 1
fi

samples=$(wc -l < "$WORK/data.txt")
sleep 30  # the training
# a made-up score: best around lr=0.01 and batch size 64
score=$(awk -v lr="$LR" -v bs="$BATCH_SIZE" -v n="$samples" 'BEGIN {
    printf "%.4f", 1 / (1 + (lr - 0.01) ^ 2 * 100 + (log(bs / 64) / log(2)) ^ 2 / 50) * (n / (n + 10)) }')
echo "lr=$LR batch_size=$BATCH_SIZE score=$score" > "$WORK/results/train_lr${LR}_bs$BATCH_SIZE.txt"
echo "trained lr=$LR batch_size=$BATCH_SIZE on $samples samples: score $score"

# {END}
