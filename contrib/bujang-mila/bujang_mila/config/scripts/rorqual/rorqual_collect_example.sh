#!/bin/bash
#
# Rorqual - step 3 of rorqual_offline_example.json and rorqual_proxy_example.json: collect the results.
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
# Change: what is copied (MAX_SIZE), KEEP_WORK, WORK_ROOT.

# {START}
set -euo pipefail

SCRATCH=${SCRATCH:-$HOME/links/scratch}
WORK_ROOT=${WORK_ROOT:-$SCRATCH/bujang-examples}

# python from the Alliance software stack (an ssh step runs in a non-login shell: load it)
load_python() {
    set +u
    type module >/dev/null 2>&1 || source /cvmfs/soft.computecanada.ca/config/profile/bash.sh
    module load StdEnv/2023 python/3.11
    set -u
}

WORK="$WORK_ROOT/runs/${JR_PIPELINE_ID:?run this script as a pipeline step}"

# Copy the results of every GPU job of the run into this job's output/: bujang brings the job
# folder back to your machine, the work folder stays on scratch (purged after a while)
mkdir -p output
rsync -a --max-size="${MAX_SIZE:-200M}" "$WORK/results/" output/
cp "$WORK/commit.txt" output/ 2>/dev/null || true
{
    echo "pipeline=$JR_PIPELINE_ID"
    echo "collected=$(date -Is)"
    echo "runs=$(ls "$WORK/results" | tr '\n' ' ')"
} > output/summary.txt
cat output/summary.txt
du -sh output

# KEEP_WORK=0 removes the work folder of the run (the environment in envs/ is kept)
if [ "${KEEP_WORK:-1}" = 0 ]; then
    rm -rf "$WORK"
    echo "removed $WORK"
fi

# {END}
