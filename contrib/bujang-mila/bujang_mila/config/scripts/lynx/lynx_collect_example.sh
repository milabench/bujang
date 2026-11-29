#!/bin/bash
#
# Lynx - step 3 of lynx_offline_example.json and lynx_proxy_example.json: collect the results.
#
# Runs once the GPU job succeeded: on the login node / data mover (offline pipeline) or as a small
# Slurm job (proxy pipeline). Copies the results into this job's folder, so they come back to your
# machine, and optionally removes the work folder.
#
# Work folder of a run, on scratch (the compute nodes see the same files):
#   $WORK_ROOT/runs/<run id>/code      the code (git checkout)
#                            code/data the data
#                            env       link to the environment, $WORK_ROOT/envs/<key>/
#                            results/<slurm job id>/   what each GPU job wrote
# <run id> is $JR_PIPELINE_ID, shared by the steps of one pipeline run.
#
# Change: the arguments (what is copied: MAX_SIZE, KEEP_WORK, WORK_ROOT).

# ---- Arguments
# work folder of the runs: relative to $SCRATCH, or absolute. KEEP IN SYNC with the other steps
export WORK_ROOT=bujang-examples
# files larger than this are not copied back (rsync --max-size)
export MAX_SIZE=200M
# 1 keeps the work folder of the run, 0 removes it (envs/ is kept; the pipeline sets it in "env")
export KEEP_WORK=1

# {START}
set -euo pipefail

# ---- Script
# /etc/profile.d sets SCRATCH to a folder that may not exist: $HOME/myscratch then
if [ -z "${SCRATCH:-}" ] || [ ! -d "$SCRATCH" ]; then SCRATCH=$HOME/myscratch; fi
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$SCRATCH/$WORK_ROOT

WORK="$WORK_ROOT/runs/${JR_PIPELINE_ID:?run this script as a pipeline step}"

# Copy the results of every GPU job of the run into this job's output/: bujang brings the job
# folder back to your machine, the work folder stays on scratch (purged after a while)
mkdir -p output
rsync -a --max-size="$MAX_SIZE" "$WORK/results/" output/
cp "$WORK/commit.txt" output/ 2>/dev/null || true
{
    echo "pipeline=$JR_PIPELINE_ID"
    echo "collected=$(date -Is)"
    echo "runs=$(ls "$WORK/results" | tr '\n' ' ')"
} > output/summary.txt
cat output/summary.txt
du -sh output

# KEEP_WORK=0 removes the work folder of the run (the environment in envs/ is kept)
if [ "$KEEP_WORK" = 0 ]; then
    rm -rf "$WORK"
    echo "removed $WORK"
fi

# {END}
