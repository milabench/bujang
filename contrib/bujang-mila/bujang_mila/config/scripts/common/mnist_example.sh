#!/bin/bash
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --time=1:00:00
#
# MNIST on the GPUs of one node, or the CPU (mnist/train.py of milabench/bujang_example): the same script on every cluster.
#
# Shows:
#   - the resources come from the profile picked at submission (partition, GPUs, CPUs, memory): the
#     training uses every GPU of the job, one process per GPU
#   - the code, MNIST and the virtualenv go to $BUJANG_WORKSPACE_DIR: on the cluster, shared by the steps
#     of a pipeline, never synced back
#   - PREPARE=1 does only that setup. The <cluster>_mnist_example pipeline runs it first on a CPU job (through
#     the SOCKS proxy where the compute nodes have no internet) or the data mover, never the login node,
#     then this script again on the GPU finds everything in the workspace
#   - the results are written on the local disk of the node ($BUJANG_TMP_DIR) and moved to output/ at the end
#     (also when the training fails), which comes back with the job folder: data.jsonl (loss, accuracy,
#     samples/s), plotted by the Overview tab of the job page. A job killed by Slurm (time limit, scancel)
#     loses them. The model stays in the workspace (checkpoints/)
#
# Change: the arguments, REPO_URL / PACKAGES for your own code, the last command.

# ---- Arguments
# training epochs
export EPOCHS=1
# batch size, per GPU
export BATCH_SIZE=64
# learning rate of the Adadelta optimizer
export LEARNING_RATE=1.0
# 1: one batch per epoch, to check the setup quickly
export DRY_RUN=0
# 1: the setup only, no training
export PREPARE=0
# the name of the job in the job list, {NAME} is the value of the argument NAME
export BUJANG_JOB_LABEL="MNIST epochs={EPOCHS} bs={BATCH_SIZE} lr={LEARNING_RATE}"

# {START}
set -euo pipefail

# ---- Script
REPO_URL=https://github.com/milabench/bujang_example.git
PACKAGES="torch torchvision argklass voir[cuda]"
DATA_URL=https://ossci-datasets.s3.amazonaws.com/mnist
WORK=$BUJANG_WORKSPACE_DIR
CODE=$WORK/bujang_example
DATA=$WORK/data
RESULTS=$BUJANG_TMP_DIR/output   # on the node, moved to $BUJANG_OUTPUT_DIR at the end
VENV=$WORK/venv

# needs internet: the code, MNIST where torchvision looks for it, the virtualenv
setup() {
    git clone --quiet --depth 1 "$REPO_URL" "$CODE"

    mkdir -p "$DATA/MNIST/raw"
    for f in train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte; do
        curl -fsSL --retry 3 "$DATA_URL/$f.gz" | gunzip > "$DATA/MNIST/raw/$f"
    done

    # uv, its python and its cache next to the workspaces, on the filesystem the compute nodes see: the
    # next runs download nothing
    local uv_root
    uv_root=$(dirname "$WORK")/.uv
    export PATH="$HOME/.local/bin:$uv_root/bin:$PATH"
    export UV_CACHE_DIR="$uv_root/cache" UV_PYTHON_INSTALL_DIR="$uv_root/python"
    command -v uv >/dev/null ||
        curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$uv_root/bin" UV_NO_MODIFY_PATH=1 sh
    uv venv --quiet --clear --python 3.12 --python-preference only-managed "$VENV"
    # shellcheck disable=SC2086  # PACKAGES is a list
    uv pip install --quiet --python "$VENV/bin/python" $PACKAGES
    # bujang.instrumentation uses the standard library only (and voir to monitor the GPUs)
    uv pip install --quiet --python "$VENV/bin/python" --no-deps "bujang>=0.1.16"
}

# the jobs of a sweep share the workspace and can start together: one does the setup, the others wait for it
# (mkdir is atomic on every filesystem, flock is not on all the network ones)
mkdir -p "$WORK"
lock=$WORK/.setup.lock
until mkdir "$lock" 2>/dev/null; do
    # left by a setup killed halfway (time limit, scancel): take it over
    if [ -n "$(find "$lock" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then rmdir "$lock" 2>/dev/null || true; continue; fi
    echo "waiting for the setup of another job in $WORK"
    sleep 15
done
setup_status=0
if [ ! -f "$WORK/ready" ]; then
    rm -rf "$CODE"   # of a setup that failed halfway
    # in the background so that set -e still stops it at the first error, and the lock is released after
    setup &
    wait $! || setup_status=$?
    [ "$setup_status" = 0 ] && touch "$WORK/ready"
fi
rmdir "$lock"
[ "$setup_status" = 0 ] || exit "$setup_status"
mkdir -p "$RESULTS"
git -C "$CODE" log -1 --format="%H %s" | tee "$RESULTS/commit.txt"
status=0

if [ "$PREPARE" = 1 ]; then
    echo "PREPARE=1: set up in $WORK, no training"
else
    nvidia-smi -L || true
    args=(--data "$DATA" --epochs "$EPOCHS" --batch-size "$BATCH_SIZE" --lr "$LEARNING_RATE" --workers 4 --save-model)
    if [ "$DRY_RUN" = 1 ]; then args+=(--dry-run); fi
    BUJANG_OUTPUT_DIR="$RESULTS" "$VENV/bin/python" "$CODE/mnist/train.py" "${args[@]}" || status=$?
fi

cp -r "$RESULTS/." "$BUJANG_OUTPUT_DIR/"
rm -rf "$RESULTS"
[ "$status" = 0 ] || exit "$status"

# {END}
