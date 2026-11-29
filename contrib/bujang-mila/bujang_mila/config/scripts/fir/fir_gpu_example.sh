#!/bin/bash
##SBATCH --account=def-<pi>          # per user: remove one '#' and set it if you have several accounts
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus=h100:1
#SBATCH --cpus-per-task=12
#SBATCH --mem=281G
#SBATCH --time=1:00:00
#
# Fir (Alliance) - MNIST on one GPU (mnist/main.py of pytorch/examples).
#
# Shows:
#   - the #SBATCH defaults for this cluster. The profile picked in the UI is passed to sbatch on
#     the command line and wins over these lines.
#   - 4 H100 per node; 1 GPU = 12 cores / 281G (profile fir/gpu/1-gpu), a whole node:
#     --gpus-per-node=h100:4 --cpus-per-task=48 --mem=0.
#   - jobs last 1h at least (5 min for tests), 7 days at most.
#   - compute nodes have internet: the job clones the code (REPO_URL at REPO_REF) and
#     mnist/main.py downloads MNIST itself, both kept on $SCRATCH for the next jobs. The
#     environment comes from the Alliance wheelhouse (CVMFS), faster and built for the cluster:
#     pip install --no-index. $SLURM_TMPDIR is the node's local disk.
#   - results: ./ is the bujang job folder, output/ (mnist_cnn.pt, train.log, metrics.txt) comes
#     back to your machine with it.
#
# Change: --account (per user), the resources, the arguments (packages, code, data, training
# settings), run_training (your command).

# ---- Arguments
# Alliance software environment: module load StdEnv/<version>
export STDENV_VERSION=2023
# python module of that environment (module spider python lists them)
export PYTHON_VERSION=3.11
# packages installed from the Alliance wheelhouse, space separated (mnist/requirements.txt)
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
SCRATCH=${SCRATCH:-$HOME/links/scratch}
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

# --- environment: a virtualenv on the node's local disk ($SLURM_TMPDIR) built from the Alliance
# wheelhouse (CVMFS, pip --no-index: wheels built for the cluster, no internet needed) ---
set +u   # the module and virtualenv scripts read unset variables
type module >/dev/null 2>&1 || source /cvmfs/soft.computecanada.ca/config/profile/bash.sh
module load StdEnv/"$STDENV_VERSION" python/"$PYTHON_VERSION"
virtualenv --no-download --quiet "$SLURM_TMPDIR/env"
source "$SLURM_TMPDIR/env/bin/activate"
set -u
pip install --no-index --no-cache-dir --quiet --upgrade pip
# shellcheck disable=SC2086  # PACKAGES is a list
pip install --no-index --no-cache-dir --quiet $PACKAGES
export XDG_CACHE_HOME="$SLURM_TMPDIR/cache"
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
