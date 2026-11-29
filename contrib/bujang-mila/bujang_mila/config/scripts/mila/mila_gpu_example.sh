#!/bin/bash
#SBATCH --partition=main
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=16G
#SBATCH --time=1:00:00
#
# Mila - MNIST on one GPU (mnist/main.py of pytorch/examples).
#
# Shows:
#   - the #SBATCH defaults for this cluster. The profile picked in the UI is passed to sbatch on
#     the command line and wins over these lines.
#   - partitions: unkillable (1 GPU, highest priority), main, long (preemptible). A GPU
#     type: --gres=gpu:a100l:1, --gres=gpu:rtx8000:1 (`sinfo -o "%G"` lists them).
#   - compute nodes have internet: the job clones the code (REPO_URL at REPO_REF), installs the
#     environment from PyPI with uv and mnist/main.py downloads MNIST itself. The code and the
#     data are kept on $SCRATCH (/network/scratch/<u>/<user>) for the next jobs; $SLURM_TMPDIR
#     is the node's local disk, erased when the job ends.
#   - results: ./ is the bujang job folder, output/ (the model, train.log, metrics.txt) comes
#     back to your machine with it.
#
# Change: the #SBATCH lines (or pick a profile), the arguments (python, packages, code, data,
# training settings), run_training (your command).







# ---- Arguments
# python version of the virtualenv (uv downloads it)
export PYTHON_VERSION=3.12
# packages installed from PyPI, space separated (mnist/requirements.txt)
export PACKAGES="torch torchvision"
# git repository of the code
export REPO_URL=https://github.com/pytorch/examples.git
# branch, tag or commit to check out (a commit: the flags of mnist/main.py may change on main)
export REPO_REF=acc295dc7b90714f1bf47f06004fc19a7fe235c4
# checkout of the code, reused by the next jobs: relative to $SCRATCH, or absolute
# (empty: code/ in the job folder)
export CODE_DIR=bujang-examples/pytorch-examples
# MNIST (<DATA_DIR>/MNIST/raw, downloaded the first time): relative to $SCRATCH, or absolute
export DATA_DIR=bujang-examples/data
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
if [ -z "$CODE_DIR" ]; then CODE_DIR=$JOB_DIR/code; fi
[[ $CODE_DIR = /* ]] || CODE_DIR=$SCRATCH/$CODE_DIR
[[ $DATA_DIR = /* ]] || DATA_DIR=$SCRATCH/$DATA_DIR
mkdir -p output "$CODE_DIR" "$DATA_DIR"

# --- the code: REPO_REF only (shallow fetch); jobs sharing the checkout wait for each other ---
fetch_code() {
    exec 9> "$CODE_DIR.lock"
    flock -w 600 9
    [ -d "$CODE_DIR/.git" ] || git -C "$CODE_DIR" init --quiet
    git -C "$CODE_DIR" fetch --quiet --depth 1 "$REPO_URL" "$REPO_REF"
    git -C "$CODE_DIR" checkout --quiet --force FETCH_HEAD
    echo "$REPO_REF" > "$CODE_DIR/.git/bujang_ref"
    exec 9>&-
}
fetch_code
git -C "$CODE_DIR" log -1 --format="%H %s" | tee output/commit.txt

# --- environment: a uv virtualenv on the node's local disk ($SLURM_TMPDIR). The compute nodes
# have internet: packages come from PyPI, cached on $SCRATCH ---
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export UV_CACHE_DIR="$SCRATCH/.cache/uv" UV_LINK_MODE=copy
uv venv --quiet --python "$PYTHON_VERSION" "$SLURM_TMPDIR/env"
source "$SLURM_TMPDIR/env/bin/activate"
# shellcheck disable=SC2086  # PACKAGES is a list
uv pip install --quiet $PACKAGES
nvidia-smi -L || true

# --- training: mnist/main.py reads MNIST in ../data and saves mnist_cnn.pt in the current
# folder. It runs in output/, with ./data a link to DATA_DIR (downloaded there if missing) ---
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
