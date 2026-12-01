#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# Step 1 of sweep_pipeline.json: prepare the data every branch of the sweep reads.
#
# Shows:
#   - the first step of a fan-out: the three training branches start only once it succeeded
#     (each waits on it with afterok), together, as parallel Slurm jobs.
#   - the work folder of the run ($WORK_ROOT/$BUJANG_PIPELINE_ID/) that every step of the run finds.
#
# Change: the arguments (WORK_ROOT: a filesystem the compute nodes share; SAMPLES) and the commands.

# ---- Arguments
# work folder of the runs, relative to $HOME or absolute, shared with the compute nodes (same in every sweep_*.sh)
export WORK_ROOT=scratch/bujang-work
# number of samples written to the data file
export SAMPLES=1000

# {START}
set -euo pipefail

# ---- Script
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$HOME/$WORK_ROOT
WORK="$WORK_ROOT/${BUJANG_PIPELINE_ID:?run this script as a pipeline step}"

mkdir -p "$WORK/results"
seq 1 "$SAMPLES" > "$WORK/data.txt"
echo "wrote $SAMPLES samples to $WORK/data.txt ($(hostname))"

# {END}
