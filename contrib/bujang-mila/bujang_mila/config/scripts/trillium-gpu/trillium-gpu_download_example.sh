#!/bin/bash
#
# Trillium GPU - step 1 of trillium-gpu_gpu_example.json and trillium-gpu_proxy_example.json: download the code and MNIST.
#
# The compute nodes have no internet. This step runs where there is, and puts on scratch (the
# compute nodes see the same files) what trillium-gpu_gpu_example.sh reads:
#   CODE_DIR                    pytorch/examples at REPO_REF (a shallow fetch: one commit)
#   DATA_DIR/MNIST/raw/<file>   the MNIST files, uncompressed, where torchvision looks for them:
#                               datasets.MNIST(DATA_DIR, download=True) finds them, downloads nothing
# No python or torch needed for the data: curl, from the mirror torchvision downloads from
# (torchvision.datasets.MNIST.mirrors). Run it again: what is there is kept, the checkout is updated.
#
# Runs in the pipelines
#   trillium-gpu_gpu_example: on the data mover tri-dm1, an ssh step outside of Slurm
#     (profile trillium-gpu/datamover/datamover). Shared with other users: downloads only, nothing heavy.
#   trillium-gpu_proxy_example: a small Slurm job with "proxy": true. The compute node
#     reaches the internet through an ssh SOCKS tunnel to the login node (git, curl use it).
#
# Change: the arguments (the pipeline sets REPO_REF, CODE_DIR, DATA_DIR in "env", the same
# values in both steps), DATA_URL for another mirror.

# ---- Arguments
# git repository of the code
export REPO_URL=https://github.com/pytorch/examples.git
# branch, tag or commit to check out (a commit: the flags of mnist/main.py may change on main)
export REPO_REF=acc295dc7b90714f1bf47f06004fc19a7fe235c4
# checkout of the code: relative to $SCRATCH, or absolute
export CODE_DIR=bujang-examples/pytorch-examples
# MNIST goes to <DATA_DIR>/MNIST/raw: relative to $SCRATCH, or absolute
export DATA_DIR=bujang-examples/data
# where torchvision downloads MNIST from (<DATA_URL>/<file>.gz)
export DATA_URL=https://ossci-datasets.s3.amazonaws.com/mnist
# the MNIST files, space separated (datasets.MNIST.resources, without .gz)
export DATA_FILES="train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte"

# {START}
set -euo pipefail

# ---- Script
SCRATCH=${SCRATCH:-$HOME/links/scratch}
[[ $CODE_DIR = /* ]] || CODE_DIR=$SCRATCH/$CODE_DIR
[[ $DATA_DIR = /* ]] || DATA_DIR=$SCRATCH/$DATA_DIR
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

# {END}
