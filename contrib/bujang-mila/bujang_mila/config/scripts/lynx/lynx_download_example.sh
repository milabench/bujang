#!/bin/bash
#
# Lynx - step 1 of lynx_gpu_example.json and lynx_proxy_example.json: download the code and MNIST.
#
# The compute nodes have no internet. This step runs where there is, and puts on scratch (the
# compute nodes see the same files) what lynx_gpu_example.sh reads:
#   CODE_DIR                    pytorch/examples at REPO_REF (a shallow fetch: one commit)
#   DATA_DIR/MNIST/raw/<file>   the MNIST files, uncompressed, where torchvision looks for them:
#                               datasets.MNIST(DATA_DIR, download=True) finds them, downloads nothing
#   VENV                        the virtualenv of the job: torch, torchvision (uv, from PyPI)
# No python or torch needed for the data: curl, from the mirror torchvision downloads from
# (torchvision.datasets.MNIST.mirrors). Run it again: what is there is kept, the checkout is updated.
#
# Runs in the pipelines
#   lynx_gpu_example: on the login node lynx1, an ssh step outside of Slurm
#     (profile lynx/login/login). Shared with other users: downloads only, nothing heavy.
#   lynx_proxy_example: a small Slurm job with "proxy": true. The compute node
#     reaches the internet through an ssh SOCKS tunnel to the login node (git, curl, uv use it).
#
# Change: the arguments (the pipeline sets REPO_REF, CODE_DIR, DATA_DIR, VENV in "env", the same
# values in both steps), DATA_URL for another mirror.

# ---- Arguments
# git repository of the code
export REPO_URL=https://github.com/pytorch/examples.git
# branch, tag or commit to check out (a commit: the flags of mnist/main.py may change on main)
export REPO_REF=acc295dc7b90714f1bf47f06004fc19a7fe235c4
# checkout of the code: relative to $HOME, or absolute
export CODE_DIR=myscratch/bujang-examples/pytorch-examples
# MNIST goes to <DATA_DIR>/MNIST/raw: relative to $HOME, or absolute
export DATA_DIR=myscratch/bujang-examples/data
# where torchvision downloads MNIST from (<DATA_URL>/<file>.gz)
export DATA_URL=https://ossci-datasets.s3.amazonaws.com/mnist
# the MNIST files, space separated (datasets.MNIST.resources, without .gz)
export DATA_FILES="train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte"
# python version of the virtualenv, downloaded by uv
export PYTHON_VERSION=3.12
# packages of the virtualenv, from PyPI (mnist/requirements.txt)
export PACKAGES="torch torchvision"
# the virtualenv of the GPU job: relative to $HOME, or absolute
export VENV=myscratch/venvs/torch

# {START}
set -euo pipefail

# ---- Script
[[ $CODE_DIR = /* ]] || CODE_DIR=$HOME/$CODE_DIR
[[ $DATA_DIR = /* ]] || DATA_DIR=$HOME/$DATA_DIR
[[ $VENV = /* ]] || VENV=$HOME/$VENV
mkdir -p output "$CODE_DIR" "$DATA_DIR/MNIST/raw"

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

# 3. the virtualenv of the GPU job (the compute nodes have no module system for python): python
# itself is downloaded by uv next to it, on scratch, so the compute nodes use the same interpreter
UV_ROOT=$(dirname "$VENV")/.uv
export UV_PYTHON_INSTALL_DIR="$UV_ROOT/python" UV_CACHE_DIR="$UV_ROOT/cache"
UV=$HOME/.local/bin/uv
if [ ! -x "$UV" ]; then
    UV=$UV_ROOT/bin/uv
    [ -x "$UV" ] || curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$UV_ROOT/bin" UV_NO_MODIFY_PATH=1 sh
fi
exec 9> "$VENV.lock"
flock -w 3600 9
[ -x "$VENV/bin/python" ] || "$UV" venv --python "$PYTHON_VERSION" --python-preference only-managed "$VENV"
# shellcheck disable=SC2086  # PACKAGES is a list
"$UV" pip install --python "$VENV/bin/python" $PACKAGES
exec 9>&-
"$UV" pip list --python "$VENV/bin/python" | tee output/packages.txt

# {END}
