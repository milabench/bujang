#!/bin/bash
##SBATCH --account=def-<pi>          # per user: remove one '#' and set it if you have several accounts
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=1
#SBATCH --time=1:00:00
#
# Trillium GPU (Alliance / SciNet) - MNIST on one GPU, offline (mnist/main.py of pytorch/examples).
#
# Shows:
#   - the #SBATCH defaults for this cluster. The profile picked in the UI is passed to sbatch on
#     the command line and wins over these lines.
#   - 1 GPU (24 cores / 188G, fixed by the request) or whole nodes of 4 H100
#     (--gpus-per-node=4 --cpus-per-task=96 --mem=0). No other GPU count, no MIG.
#   - 15 min to 24h; debug partition: --partition=debug (1 GPU 2h, 4 GPUs 30 min).
#   - compute nodes have NO internet: the code (pytorch/examples at REPO_REF, in CODE_DIR) and
#     MNIST (in DATA_DIR) are downloaded beforehand on scratch, on the data mover tri-dm1, by
#     trillium-gpu_download_example.sh: step 1 of the trillium-gpu_gpu_example pipeline. The job
#     stops with an error if they are missing: submit the pipeline, or run its download step
#     once, then this script.
#   - compute nodes can only write to scratch (not $HOME); $SLURM_TMPDIR is a RAM disk. The
#     environment comes from the Alliance wheelhouse (CVMFS, offline).
#   - results: ./ is the bujang job folder, output/ (mnist_cnn.pt, train.log, metrics.txt) comes
#     back to your machine with it.
#
# Change: --account (per user), the resources, the arguments (packages, code and data folders:
# the same as the download step, training settings), run_training (your command).

# ---- Arguments
# Alliance software environment: module load StdEnv/<version>
export STDENV_VERSION=2023
# python module of that environment (module spider python lists them)
export PYTHON_VERSION=3.11
# packages installed from the Alliance wheelhouse, space separated (mnist/requirements.txt)
export PACKAGES="torch torchvision"
# checkout of pytorch/examples made by the download step: relative to $SCRATCH, or absolute
export CODE_DIR=bujang-examples/pytorch-examples
# MNIST (<DATA_DIR>/MNIST/raw) downloaded by the download step: relative to $SCRATCH, or absolute
export DATA_DIR=bujang-examples/data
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
SCRATCH=${SCRATCH:-$HOME/links/scratch}
JOB_DIR=$PWD
[[ $CODE_DIR = /* ]] || CODE_DIR=$SCRATCH/$CODE_DIR
[[ $DATA_DIR = /* ]] || DATA_DIR=$SCRATCH/$DATA_DIR
mkdir -p output

# --- the code and the data, on scratch: the compute nodes have no internet, the download step
# (trillium-gpu_download_example.sh, step 1 of the trillium-gpu_gpu_example pipeline) put them there ---
missing() {
    echo "error: $1" >&2
    echo "run the trillium-gpu_gpu_example pipeline, or its download step (trillium-gpu_download_example.sh), first" >&2
    exit 1
}
[ -f "$CODE_DIR/mnist/main.py" ] || missing "no pytorch/examples checkout in $CODE_DIR (CODE_DIR)"
[ "$(cat "$CODE_DIR/.git/bujang_ref" 2>/dev/null)" = "$REPO_REF" ] ||
    missing "$CODE_DIR is not checked out at REPO_REF=$REPO_REF"
for f in train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte; do
    [ -s "$DATA_DIR/MNIST/raw/$f" ] || missing "no MNIST in DATA_DIR: $DATA_DIR/MNIST/raw/$f is missing"
done
git -C "$CODE_DIR" log -1 --format="%H %s" | tee output/commit.txt

# --- environment: a virtualenv on the node's local disk ($SLURM_TMPDIR) built from the Alliance
# wheelhouse (CVMFS, pip --no-index: wheels built for the cluster, offline) ---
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
