#!/bin/bash
#SBATCH --partition=unkillable-cpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=2
#SBATCH --mem=16G
#SBATCH --time=0:30:00
#
# Mila - step 1 of mila_split_example.json: download the code, MNIST and the environment on a CPU node.
#
# The GPU job (mila_gpu_example.sh, step 2) would do all this itself, but on a GPU: this step does
# it on a CPU node first, so that the GPU time goes to the training. It puts on $SCRATCH (every
# node sees the same files) what mila_gpu_example.sh reads:
#   CODE_DIR                    pytorch/examples at REPO_REF (a shallow fetch: one commit)
#   DATA_DIR/MNIST/raw/<file>   the MNIST files, uncompressed, where torchvision looks for them:
#                               datasets.MNIST(DATA_DIR, download=True) finds them, downloads nothing
#   VENV                        a uv virtualenv with PACKAGES (torch: the CUDA wheels from PyPI,
#                               they run on the GPU nodes; installing them needs no GPU)
# The compute nodes have internet: no proxy, no login node step. Run it again: what is there is
# kept, the checkout is updated, the virtualenv checked.
#
# Change: the #SBATCH lines (or pick a profile: mila/partitions/unkillable-cpu, main-cpu), the
# arguments (the pipeline sets REPO_REF, CODE_DIR, DATA_DIR, VENV in "env", the same values in
# both steps), DATA_URL for another mirror.

# ---- Arguments
# python version of the virtualenv (uv downloads it)
export PYTHON_VERSION=3.12
# packages installed from PyPI, space separated (mnist/requirements.txt)
export PACKAGES="torch torchvision"
# git repository of the code
export REPO_URL=https://github.com/pytorch/examples.git
# branch, tag or commit to check out (a commit: the flags of mnist/main.py may change on main)
export REPO_REF=acc295dc7b90714f1bf47f06004fc19a7fe235c4
# checkout of the code: relative to $SCRATCH, or absolute
export CODE_DIR=bujang-examples/pytorch-examples
# MNIST goes to <DATA_DIR>/MNIST/raw: relative to $SCRATCH, or absolute
export DATA_DIR=bujang-examples/data
# virtualenv: relative to $SCRATCH, or absolute
export VENV=bujang-examples/mila-venv
# where torchvision downloads MNIST from (<DATA_URL>/<file>.gz)
export DATA_URL=https://ossci-datasets.s3.amazonaws.com/mnist
# the MNIST files, space separated (datasets.MNIST.resources, without .gz)
export DATA_FILES="train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte"

# {START}
set -euo pipefail

# ---- Script
[[ $CODE_DIR = /* ]] || CODE_DIR=$SCRATCH/$CODE_DIR
[[ $DATA_DIR = /* ]] || DATA_DIR=$SCRATCH/$DATA_DIR
[[ $VENV = /* ]] || VENV=$SCRATCH/$VENV
mkdir -p output "$CODE_DIR" "$DATA_DIR/MNIST/raw" "$(dirname "$VENV")"

# 1. the code at REPO_REF (branch, tag or commit), one commit. The job checks .git/bujang_ref.
# Two runs updating the same checkout wait for each other
exec 9> "$CODE_DIR.lock"
flock -w 600 9
[ -d "$CODE_DIR/.git" ] || git -C "$CODE_DIR" init --quiet
git -C "$CODE_DIR" fetch --quiet --depth 1 "$REPO_URL" "$REPO_REF"
git -C "$CODE_DIR" checkout --quiet --force FETCH_HEAD
echo "$REPO_REF" > "$CODE_DIR/.git/bujang_ref"
exec 9>&-
git -C "$CODE_DIR" log -1 --format="%H %s" | tee output/commit.txt

# 2. MNIST, uncompressed in MNIST/raw (torchvision keeps the .gz too, it does not need them)
RAW=$DATA_DIR/MNIST/raw
for f in $DATA_FILES; do
    if [ ! -s "$RAW/$f" ]; then
        curl -fsSL --retry 3 "$DATA_URL/$f.gz" | gunzip > "$RAW/$f.tmp"
        mv "$RAW/$f.tmp" "$RAW/$f"
    fi
done
ls -l "$RAW" | tee output/data.txt

# 3. the virtualenv, packages from PyPI (cached on $SCRATCH). The jobs using it wait for this
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export UV_CACHE_DIR="$SCRATCH/.cache/uv" UV_LINK_MODE=copy
exec 8> "$VENV.lock"
flock -w 1200 8
[ -x "$VENV/bin/python" ] || uv venv --quiet --python "$PYTHON_VERSION" "$VENV"
# shellcheck disable=SC2086  # PACKAGES is a list
uv pip install --quiet --python "$VENV/bin/python" $PACKAGES
exec 8>&-
uv pip list --python "$VENV/bin/python" | tee output/packages.txt

# {END}
