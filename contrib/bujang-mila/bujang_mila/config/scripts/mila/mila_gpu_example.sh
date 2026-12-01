#!/bin/bash
#SBATCH --partition=main
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=16G
#SBATCH --time=1:00:00
#
# Mila - MNIST on one GPU (mnist/train.py of milabench/bujang_example).
#
# Shows:
#   - the workspace: the code, MNIST and the virtualenv go to $BUJANG_WORKSPACE_DIR
#     (~/scratch/workspace/<run>), on the cluster, never synced back. The steps of a pipeline share
#     it. The packages come from the uv cache on $SCRATCH after the first run.
#   - PREPARE=1: the setup only, no training, e.g. on a CPU node first so the GPU time goes to the
#     training: step 1 of mila_split_example (profile mila/partitions/unkillable-cpu, which drops
#     the GPU of the #SBATCH lines), then the same script with PREPARE=0 on a GPU finds it all there.
#   - the results: output/ ($BUJANG_OUTPUT_DIR) comes back to your machine with the job folder:
#     data.jsonl, the training data (loss, accuracy, samples/s) that train.py writes with
#     bujang.logs, plotted by the Overview tab of the job page; log.jsonl, its messages. The model
#     is not a result to sync back: it goes to $BUJANG_WORKSPACE_DIR/checkpoints.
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
REPO_URL=https://github.com/milabench/bujang_example.git
REPO_REF=main
# bujang.logs uses the standard library only: bujang goes in without its server dependencies
PACKAGES="torch torchvision argklass"
BUJANG="bujang>=0.1.13"
DATA_URL=https://ossci-datasets.s3.amazonaws.com/mnist
DATA_FILES="train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte"
CODE=$BUJANG_WORKSPACE_DIR/bujang_example
DATA=$BUJANG_WORKSPACE_DIR/data
VENV=$BUJANG_WORKSPACE_DIR/venv-mnist

# the code at REPO_REF (one commit), fetched again by each step: a branch moves
fetch_code() {
    [ -d "$CODE/.git" ] || git init --quiet "$CODE"
    git -C "$CODE" fetch --quiet --depth 1 "$REPO_URL" "$REPO_REF"
    git -C "$CODE" checkout --quiet --force FETCH_HEAD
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
    uv pip install --quiet --python "$VENV/bin/python" --no-deps "$BUJANG"
}

# mnist/train.py writes data.jsonl and log.jsonl to $BUJANG_OUTPUT_DIR (synced back), mnist_cnn.pt to
# $BUJANG_WORKSPACE_DIR/checkpoints (stays on the cluster)
train() {
    local args=(--data "$DATA" --epochs "$EPOCHS" --batch-size "$BATCH_SIZE" --lr "$LEARNING_RATE" --save-model)
    if [ "$DRY_RUN" = 1 ]; then args+=(--dry-run); fi
    export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
    "$VENV/bin/python" "$CODE/mnist/train.py" "${args[@]}"
}

# ---- Flow
# 1. setup: what a PREPARE=1 step of the run did is kept; steps setting up together wait for each other
exec 9> "$BUJANG_WORKSPACE_DIR/setup.lock" && flock -w 1800 9
fetch_code
make_venv
fetch_data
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
