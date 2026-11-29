#!/bin/bash
#
# Rorqual - step 2 of rorqual_offline_example.json and rorqual_proxy_example.json: train on a GPU, offline.
#
# A GPU Slurm job that runs after step 1 succeeded (--dependency=afterok, or held and released by
# the ssh step). Fully offline: everything it needs was put on scratch by step 1.
#
# Work folder of a run, on scratch (the compute nodes see the same files):
#   $WORK_ROOT/runs/<run id>/code      the code (git checkout)
#                            code/data the data
#                            env       link to the environment, $WORK_ROOT/envs/<key>/
#                            results/<slurm job id>/   what each GPU job wrote
# <run id> is $JR_PIPELINE_ID, shared by the steps of one pipeline run.
#
# Change: the arguments (EPOCHS, WORK_ROOT), run_training (your command).

# ---- Arguments
# work folder of the runs: relative to $SCRATCH, or absolute. KEEP IN SYNC with the other steps
export WORK_ROOT=bujang-examples
# Alliance software environment: module load StdEnv/<version> (as in the prepare step)
export STDENV_VERSION=2023
# python module the environment was built with (as in the prepare step)
export PYTHON_VERSION=3.11
# training epochs (the pipeline sets it in "env")
export EPOCHS=1

# {START}
set -euo pipefail

# ---- Script
SCRATCH=${SCRATCH:-$HOME/links/scratch}
[[ $WORK_ROOT = /* ]] || WORK_ROOT=$SCRATCH/$WORK_ROOT

# python from the Alliance software stack (an ssh step runs in a non-login shell: load it)
load_python() {
    set +u
    type module >/dev/null 2>&1 || source /cvmfs/soft.computecanada.ca/config/profile/bash.sh
    module load StdEnv/"$STDENV_VERSION" python/"$PYTHON_VERSION"
    set -u
}

WORK="$WORK_ROOT/runs/${JR_PIPELINE_ID:?run this script as a pipeline step}"
if [ ! -f "$WORK/.prepared" ]; then
    echo "error: $WORK was not prepared (the prepare step did not complete)" >&2
    exit 1
fi

# No internet: fail fast instead of hanging on a download. The SOCKS proxy is off for this step
# ("proxy": false in the pipeline), unset in case the cluster default turned it on.
unset ALL_PROXY all_proxy HTTPS_PROXY https_proxy HTTP_PROXY http_proxy
HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 TRANSFORMERS_OFFLINE=1
PIP_NO_INDEX=1 UV_OFFLINE=1 WANDB_MODE=offline
export HF_HUB_OFFLINE HF_DATASETS_OFFLINE TRANSFORMERS_OFFLINE PIP_NO_INDEX UV_OFFLINE WANDB_MODE
# caches written while running go to the node, not to $HOME (read only on some clusters)
export XDG_CACHE_HOME="${SLURM_TMPDIR:-/tmp}/cache" TORCH_HOME="$WORK/torch"
PYTHONUNBUFFERED=1
export PYTHONUNBUFFERED

# the environment installed by the prepare step
load_python
source "$WORK/env/bin/activate"
python -c "import torch; print('torch', torch.__version__, 'cuda', torch.cuda.is_available())"

# One folder per GPU job: several run steps (a "parallel" node) can share one prepare
RUN_DIR="$WORK/results/$SLURM_JOB_ID"
mkdir -p "$RUN_DIR"

run_training() {
    cd "$WORK/code/mnist"
    python main.py --epochs "$EPOCHS" --save-model
    mv -f mnist_cnn.pt "$RUN_DIR/"
}
run_training 2>&1 | tee "$RUN_DIR/train.log"

# {END}
