#!/bin/bash
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#
# Last step of sweep_pipeline.json: the fan-in, it waits on every branch of the sweep.
#
# Shows:
#   - a step after a parallel group waits on all its branches (afterok:<id>:<id>:<id>), here on
#     two training steps and on the evaluation that ends the third branch.
#   - collecting the results of the run into ./output/ so they come back with the job folder.
#
# Change: WORK_ROOT in the arguments (same value as the other sweep_*.sh) and the commands.

# ---- Arguments
# work folder of the runs, relative to $HOME or absolute, shared with the compute nodes (same in every sweep_*.sh)
export WORK_ROOT=scratch/bujang-work

# {START}
set -euo pipefail

# ---- Script
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$HOME/$WORK_ROOT
WORK="$WORK_ROOT/${BUJANG_PIPELINE_ID:?run this script as a pipeline step}"

mkdir -p output
cp "$WORK"/results/*.txt output/
echo "results of the sweep:"
grep -h "^lr=" "$WORK"/results/train_*.txt | sort -t= -k4 -r | tee output/report.txt
echo "best: $(head -n 1 output/report.txt)"

# {END}
