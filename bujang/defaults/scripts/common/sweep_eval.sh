#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# Evaluation of one branch of sweep_pipeline.json: it waits on that branch only.
#
# Shows:
#   - a sequential group inside the parallel sweep: this step follows its own training step
#     (afterok) without waiting for the other branches, and the report waits on it in place of
#     that training step.
#
# Change: the arguments (LR, BATCH_SIZE: the same values as the training step it follows) and the commands.

# ---- Arguments
# work folder of the runs, relative to $HOME or absolute, shared with the compute nodes (same in every sweep_*.sh)
export WORK_ROOT=scratch/bujang-work
# learning rate of the branch to evaluate (the same as its training step, set by "env")
export LR=0.1
# batch size of the branch to evaluate (the same as its training step, set by "env")
export BATCH_SIZE=64

# {START}
set -euo pipefail

# ---- Script
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$HOME/$WORK_ROOT
WORK="$WORK_ROOT/${BUJANG_PIPELINE_ID:?run this script as a pipeline step}"

trained="$WORK/results/train_lr${LR}_bs$BATCH_SIZE.txt"
if [ ! -f "$trained" ]; then
    echo "error: $trained is missing, did the training of lr=$LR batch_size=$BATCH_SIZE run?" >&2
    exit 1
fi
echo "$(cat "$trained") evaluated=yes" > "$WORK/results/eval_lr${LR}_bs$BATCH_SIZE.txt"
echo "evaluated: $(cat "$trained")"

# {END}
