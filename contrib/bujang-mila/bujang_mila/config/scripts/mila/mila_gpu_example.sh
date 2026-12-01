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
#   - the workspace: the code, MNIST and the virtualenv go to $BUJANG_WORKSPACE_DIR
#     (~/scratch/workspace/<run>), on the cluster, never synced back. The steps of a pipeline share
#     it. The packages come from the uv cache on $SCRATCH after the first run.
#   - PREPARE=1: the setup only, no training, e.g. on a CPU node first so the GPU time goes to the
#     training: step 1 of mila_split_example (profile mila/partitions/unkillable-cpu, which drops
#     the GPU of the #SBATCH lines), then the same script with PREPARE=0 on a GPU finds it all there.
#   - the results: output/ ($BUJANG_OUTPUT_DIR: the model, train.log, metrics.txt) comes back to
#     your machine with the job folder.
#   - the #SBATCH defaults for this cluster. The profile picked in the UI wins over them. The
#     mila/partitions/<partition> profiles ask for the most a job of each partition may use:
#     unkillable (1 GPU, 6 CPUs, 32G, 2 days, highest priority), main (2 GPUs, 8 CPUs, 48G, 5 days),
#     long (no limit, 7 days, preempted first), short-unkillable (4 GPUs, 3 hours), and the -cpu
#     ones. A GPU type: --gres=gpu:a100l:1, --gres=gpu:l40s:1 (`sinfo -o "%G"`).
#
# Read the flow at the bottom; the functions above it hold the details.
#
# Change: the arguments (training settings), the code / packages / data constants, train().

# ---- Arguments
# training epochs (--epochs)
export EPOCHS=1
# batch size (--batch-size)
export BATCH_SIZE=64
# learning rate of the Adadelta optimizer (--lr)
export LEARNING_RATE=1.0
# 1: one batch per epoch (--dry-run), to check the setup quickly
export DRY_RUN=0
# 1: set up the code, data and virtualenv in the workspace, no training (a CPU job before the GPU one)
export PREPARE=0

# {START}
set -euo pipefail

# ---- Script
# what the run sets up in its workspace (~/scratch/workspace/<run>, kept on the cluster, not synced)
REPO_URL=https://github.com/pytorch/examples.git
REPO_REF=acc295dc7b90714f1bf47f06004fc19a7fe235c4   # a commit: the flags of mnist/main.py may change
PACKAGES="torch torchvision"
DATA_URL=https://ossci-datasets.s3.amazonaws.com/mnist
DATA_FILES="train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte"
CODE=$BUJANG_WORKSPACE_DIR/pytorch-examples-${REPO_REF:0:12}
DATA=$BUJANG_WORKSPACE_DIR/data
VENV=$BUJANG_WORKSPACE_DIR/venv-mnist

# the code at REPO_REF (one commit), unless already there
fetch_code() {
    [ -d "$CODE" ] && return
    rm -rf "$CODE.tmp" && git init --quiet "$CODE.tmp"
    git -C "$CODE.tmp" fetch --quiet --depth 1 "$REPO_URL" "$REPO_REF"
    git -C "$CODE.tmp" checkout --quiet FETCH_HEAD
    mv "$CODE.tmp" "$CODE"
}

# MNIST uncompressed in <DATA>/MNIST/raw: torchvision finds it there and downloads nothing
fetch_data() {
    mkdir -p "$DATA/MNIST/raw"
    for f in $DATA_FILES; do
        [ -s "$DATA/MNIST/raw/$f" ] && continue
        curl -fsSL --retry 3 "$DATA_URL/$f.gz" | gunzip > "$DATA/MNIST/raw/$f.tmp"
        mv "$DATA/MNIST/raw/$f.tmp" "$DATA/MNIST/raw/$f"
    done
}

# a uv virtualenv with PACKAGES (from the uv cache on $SCRATCH after the first run)
make_venv() {
    export PATH="$HOME/.local/bin:$PATH" UV_CACHE_DIR="$SCRATCH/.cache/uv" UV_LINK_MODE=copy
    command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
    [ -x "$VENV/bin/python" ] || uv venv --quiet --python 3.12 "$VENV"
    # shellcheck disable=SC2086  # PACKAGES is a list
    uv pip install --quiet --python "$VENV/bin/python" $PACKAGES
}

# mnist/main.py reads ../data and saves mnist_cnn.pt in the current folder: it runs in output/
train() (   # a subshell: the cd stays in it
    local args=(--epochs "$EPOCHS" --batch-size "$BATCH_SIZE" --lr "$LEARNING_RATE" --save-model)
    if [ "$DRY_RUN" = 1 ]; then args+=(--dry-run); fi
    ln -sfn "$DATA" "$BUJANG_JOB_DIR/data"
    cd "$BUJANG_OUTPUT_DIR"
    export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
    "$VENV/bin/python" "$CODE/mnist/main.py" "${args[@]}" 2>&1 | tee train.log
    grep "^Test set" train.log | tee metrics.txt
)

# ---- Flow
# 1. setup: what a PREPARE=1 step of the run did is kept; steps setting up together wait for each other
exec 9> "$BUJANG_WORKSPACE_DIR/setup.lock" && flock -w 1800 9
fetch_code
fetch_data
make_venv
exec 9>&-
git -C "$CODE" log -1 --format="%H %s" | tee "$BUJANG_OUTPUT_DIR/commit.txt"

# 2. training, unless PREPARE=1
if [ "$PREPARE" = 1 ]; then
    echo "PREPARE=1: set up in $BUJANG_WORKSPACE_DIR, no training"
else
    nvidia-smi -L || true
    train
fi

# {END}
