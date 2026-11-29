#!/bin/bash
#
# Rorqual - step 1 of rorqual_offline_example.json and rorqual_proxy_example.json: fetch the code and the data, install the environment.
#
# Runs where there is internet:
#   offline pipeline  on the login node (ssh step, profile rorqual/login/login), outside of Slurm. No GPU, shared with other users:
#                     downloads and installs only, nothing heavy.
#   proxy pipeline    as a small Slurm job with "proxy": true: the compute node reaches the
#                     internet through an ssh SOCKS tunnel to the login node (git, curl and uv
#                     use it; pip needs PySocks, python's urllib does not support it).
# The environment is installed once per set of PACKAGES and reused by the next runs.
#
# Work folder of a run, on scratch (the compute nodes see the same files):
#   $WORK_ROOT/runs/<run id>/code      the code (git checkout)
#                            code/data the data
#                            env       link to the environment, $WORK_ROOT/envs/<key>/
#                            results/<slurm job id>/   what each GPU job wrote
# <run id> is $JR_PIPELINE_ID, shared by the steps of one pipeline run.
#
# Change: REPO_URL / REPO_REF / PACKAGES (or "env" in the pipeline), fetch_data, WORK_ROOT.

# {START}
set -euo pipefail

SCRATCH=${SCRATCH:-$HOME/links/scratch}
WORK_ROOT=${WORK_ROOT:-$SCRATCH/bujang-examples}

# python from the Alliance software stack (an ssh step runs in a non-login shell: load it)
load_python() {
    set +u
    type module >/dev/null 2>&1 || source /cvmfs/soft.computecanada.ca/config/profile/bash.sh
    module load StdEnv/2023 python/3.11
    set -u
}

# Settings, also set by "env" of the step in the pipeline JSON. KEEP IN SYNC with the other steps.
REPO_URL=${REPO_URL-https://github.com/pytorch/examples.git}
REPO_REF=${REPO_REF-main}
PACKAGES=${PACKAGES-"torch torchvision"}

install_env() {   # <env dir>
    load_python
    virtualenv --no-download "$1"
    source "$1/bin/activate"
    pip install --no-index --upgrade pip
    # pip needs PySocks to go through the SOCKS proxy (proxy pipeline)
    if [ -n "${ALL_PROXY:-}" ]; then pip install --no-index PySocks; fi
    # the Alliance wheelhouse first (built for the cluster, offline), PyPI for the others
    pip install --no-index $PACKAGES || pip install $PACKAGES
}

# The work folder of the run, shared by its steps ($JR_PIPELINE_ID), and the environment, shared
# by the runs that install the same packages
WORK="$WORK_ROOT/runs/${JR_PIPELINE_ID:?run this script as a pipeline step}"
ENV_KEY=$(echo "$PACKAGES $(uname -m)" | sha1sum | cut -c1-12)
ENV_DIR="$WORK_ROOT/envs/$ENV_KEY"
mkdir -p "$WORK" "$ENV_DIR"
echo "work folder $WORK, environment $ENV_DIR"

# 1. the code
if [ -d "$WORK/code/.git" ]; then
    git -C "$WORK/code" fetch origin "$REPO_REF"
else
    git clone "$REPO_URL" "$WORK/code"
fi
git -C "$WORK/code" checkout -f "$REPO_REF"
git -C "$WORK/code" log -1 --format="%H %s" | tee "$WORK/commit.txt"

# 2. the environment, built once: two runs preparing it at the same time wait for each other
exec 9> "$ENV_DIR.lock"
flock -w 7200 9
if [ -f "$ENV_DIR/.ready" ]; then
    echo "environment already installed, reused"
else
    install_env "$ENV_DIR"
    touch "$ENV_DIR/.ready"
fi
ln -sfn "$ENV_DIR" "$WORK/env"

# 3. the data. curl (not python) so it also works through the SOCKS proxy.
# pytorch/examples mnist/main.py reads ../data from mnist/: $WORK/code/data
fetch_data() {
    local raw="$WORK/code/data/MNIST/raw" f
    mkdir -p "$raw"
    for f in train-images-idx3-ubyte train-labels-idx1-ubyte t10k-images-idx3-ubyte t10k-labels-idx1-ubyte; do
        [ -f "$raw/$f" ] && continue
        curl -fsSL --retry 3 "https://ossci-datasets.s3.amazonaws.com/mnist/$f.gz" | gunzip > "$raw/$f.tmp"
        mv "$raw/$f.tmp" "$raw/$f"
    done
}
fetch_data

# the run step checks this file: a failed prepare never leaves a half ready folder behind
date -Is > "$WORK/.prepared"
mkdir -p output
cp "$WORK/commit.txt" output/
echo "prepared $WORK"

# {END}
