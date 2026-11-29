#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# Step 1 of two_step_pipeline.json: prepare something the next step needs.
#
# Shows:
#   - the steps of one pipeline run share $JR_PIPELINE_ID: use it to name a work folder
#     that every step finds (here $WORK_ROOT/<run id>/). Each step still has its own job
#     folder for its logs.
#   - "env" of the job in the pipeline JSON: MESSAGE below is set there, the script reads
#     it as ${MESSAGE-default} so it also runs on its own.
#   - a failure (non-zero exit) here cancels the next step: it waits with afterok.
#
# Change: WORK_ROOT (a filesystem the compute nodes share, e.g. scratch) and the commands.

# {START}
set -euo pipefail

WORK_ROOT=${WORK_ROOT:-$HOME/scratch/bujang-work}
WORK="$WORK_ROOT/${JR_PIPELINE_ID:?run this script as a pipeline step}"
MESSAGE=${MESSAGE-"prepared by step 1"}

mkdir -p "$WORK"
echo "$MESSAGE ($(hostname), $(date -Is))" > "$WORK/prepared.txt"
echo "wrote $WORK/prepared.txt"

# {END}
