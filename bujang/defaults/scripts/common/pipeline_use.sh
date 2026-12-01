#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# Step 2 of two_step_pipeline.json: runs once step 1 succeeded (--dependency=afterok).
#
# Shows:
#   - finding the work folder of step 1 through $BUJANG_PIPELINE_ID
#   - copying the result into ./output/ so it comes back with the job folder
#     (the work folder stays on the cluster).
#
# Change: WORK_ROOT in the arguments (same value as in pipeline_prepare.sh) and the commands.

# ---- Arguments
# work folder of the runs, relative to $HOME or absolute, shared with the compute nodes (same in pipeline_prepare.sh)
export WORK_ROOT=scratch/bujang-work

# {START}
set -euo pipefail

# ---- Script
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$HOME/$WORK_ROOT
WORK="$WORK_ROOT/${BUJANG_PIPELINE_ID:?run this script as a pipeline step}"

if [ ! -f "$WORK/prepared.txt" ]; then
    echo "error: $WORK/prepared.txt is missing, did step 1 run?" >&2
    exit 1
fi

mkdir -p output
cp "$WORK/prepared.txt" output/
echo "step 2 read: $(cat "$WORK/prepared.txt")"

# {END}
