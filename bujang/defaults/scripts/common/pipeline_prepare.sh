#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# Step 1 of two_step_pipeline.json: prepare something the next step needs.
#
# Shows:
#   - the steps of one pipeline run share $BUJANG_PIPELINE_ID: use it to name a work folder
#     that every step finds (here $WORK_ROOT/<run id>/). Each step still has its own job
#     folder for its logs.
#   - "env" of the job in the pipeline JSON overrides an argument for this step: MESSAGE is
#     set there. On its own the script uses the value of its arguments section.
#   - a failure (non-zero exit) here cancels the next step: it waits with afterok.
#
# Change: the arguments (WORK_ROOT: a filesystem the compute nodes share, e.g. scratch; MESSAGE)
# and the commands.

# ---- Arguments
# work folder of the runs, relative to $HOME or absolute, shared with the compute nodes (same in pipeline_use.sh)
export WORK_ROOT=scratch/bujang-work
# what is written for step 2 (two_step_pipeline.json sets it in "env")
export MESSAGE="prepared by step 1"

# {START}
set -euo pipefail

# ---- Script
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$HOME/$WORK_ROOT
WORK="$WORK_ROOT/${BUJANG_PIPELINE_ID:?run this script as a pipeline step}"

mkdir -p "$WORK"
echo "$MESSAGE ($(hostname), $(date -Is))" > "$WORK/prepared.txt"
echo "wrote $WORK/prepared.txt"

# {END}
