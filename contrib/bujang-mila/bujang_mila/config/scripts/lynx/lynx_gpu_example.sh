#!/bin/bash
#SBATCH --partition=gpubase_bynode_b0
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-task=b200:1
#SBATCH --cpus-per-task=14
#SBATCH --mem=240G
#SBATCH --time=1:00:00
#
# Lynx - MNIST on one GPU, offline (mnist/main.py of pytorch/examples).
#
# Shows:
#   - the #SBATCH defaults for this cluster. The profile picked in the UI is passed to sbatch on
#     the command line and wins over these lines.
#   - no default partition: B200 nodes (8 GPUs) gpubase_bynode_b0, RTX PRO 6000 gpubase_main_rtx
#     (--gpus-per-task=rtx:1). 1 B200 = 14 cores / 240G (profile lynx/b200/1x1xB200).
#   - compute nodes have NO internet: the code (pytorch/examples at REPO_REF, in CODE_DIR) and
#     MNIST (in DATA_DIR) are downloaded beforehand on scratch, on the login node lynx1, by
#     lynx_download_example.sh: step 1 of the lynx_gpu_example pipeline. The job
#     stops with an error if they are missing: submit the pipeline, or run its download step
#     once, then this script.
#   - no module system for python on the compute nodes: the download step also makes the
#     virtualenv (VENV, with uv), on scratch ($HOME/myscratch).
#   - results: ./ is the bujang job folder, output/ (mnist_cnn.pt, train.log, metrics.txt) comes
#     back to your machine with it.
#
# Change: the resources, the arguments (VENV, code and data folders: the same as the download
# step, training settings), run_training (your command).

# ---- Arguments
# virtualenv made by the download step (torch, torchvision): relative to $HOME, or absolute
export VENV=myscratch/venvs/torch
# checkout of pytorch/examples made by the download step: relative to $HOME, or absolute
export CODE_DIR=myscratch/bujang-examples/pytorch-examples
# MNIST (<DATA_DIR>/MNIST/raw) downloaded by the download step: relative to $HOME, or absolute
export DATA_DIR=myscratch/bujang-examples/data
# branch, tag or commit the download step checked out (the job checks it)
export REPO_REF=acc295dc7b90714f1bf47f06004fc19a7fe235c4
# training epochs (--epochs)
export EPOCHS=1
# batch size (--batch-size)
export BATCH_SIZE=64
# learning rate of the Adadelta optimizer (--lr)
export LEARNING_RATE=1.0
# 1: one batch per epoch (--dry-run), to check the setup quickly
export DRY_RUN=0

# {START}
set -euo pipefail

# ---- Script
JOB_DIR=$PWD
[[ $CODE_DIR = /* ]] || CODE_DIR=$HOME/$CODE_DIR
[[ $DATA_DIR = /* ]] || DATA_DIR=$HOME/$DATA_DIR
mkdir -p output

# --- the code and the data, on scratch: the compute nodes have no internet, the download step
# (lynx_download_example.sh, step 1 of the lynx_gpu_example pipeline) put them there ---
missing() {
    echo "error: $1" >&2
    echo "run the lynx_gpu_example pipeline, or its download step (lynx_download_example.sh), first" >&2
    exit 1
}
[ -f "$CODE_DIR/mnist/main.py" ] || missing "no pytorch/examples checkout in $CODE_DIR (CODE_DIR)"
[ "$(cat "$CODE_DIR/.git/bujang_ref" 2>/dev/null)" = "$REPO_REF" ] ||
    missing "$CODE_DIR is not checked out at REPO_REF=$REPO_REF"
for f in train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte; do
    [ -s "$DATA_DIR/MNIST/raw/$f" ] || missing "no MNIST in DATA_DIR: $DATA_DIR/MNIST/raw/$f is missing"
done
[[ $VENV = /* ]] || VENV=$HOME/$VENV
[ -x "$VENV/bin/python" ] || missing "no virtualenv at $VENV (VENV)"
git -C "$CODE_DIR" log -1 --format="%H %s" | tee output/commit.txt

# --- environment: the compute nodes have no module system for python: the virtualenv made by the
# download step, on scratch (python itself was downloaded by uv next to it) ---
set +u
source "$VENV/bin/activate"
set -u
export XDG_CACHE_HOME="${SLURM_TMPDIR:-/tmp}/cache"

# no internet: fail fast instead of hanging on a download
PIP_NO_INDEX=1
UV_OFFLINE=1
export PIP_NO_INDEX UV_OFFLINE
nvidia-smi -L || true

# --- training: mnist/main.py reads MNIST in ../data and saves mnist_cnn.pt in the current
# folder. It runs in output/, with ./data a link to DATA_DIR (already there: nothing is downloaded) ---
run_training() (   # a subshell: the cd stays in it
    local args=(--epochs "$EPOCHS" --batch-size "$BATCH_SIZE" --lr "$LEARNING_RATE" --save-model)
    if [ "$DRY_RUN" = 1 ]; then args+=(--dry-run); fi
    ln -sfn "$DATA_DIR" "$JOB_DIR/data"
    cd "$JOB_DIR/output"
    python "$CODE_DIR/mnist/main.py" "${args[@]}" 2>&1 | tee train.log
    grep "^Test set" train.log > metrics.txt
)
PYTHONUNBUFFERED=1
OMP_NUM_THREADS=${SLURM_CPUS_PER_TASK:-1}
export PYTHONUNBUFFERED OMP_NUM_THREADS
run_training
cat output/metrics.txt

# {END}
