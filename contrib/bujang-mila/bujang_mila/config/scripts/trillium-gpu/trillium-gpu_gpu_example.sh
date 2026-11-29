#!/bin/bash
##SBATCH --account=def-<pi>          # per user: remove one '#' and set it if you have several accounts
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=1
#SBATCH --time=1:00:00
#
# Trillium GPU (Alliance / SciNet) - a PyTorch GPU job: DistributedDataParallel on one or several nodes.
#
# Shows:
#   - the #SBATCH defaults for this cluster. The profile picked in the UI is passed to sbatch on
#     the command line and wins over these lines.
#   - 1 GPU (24 cores / 188G, fixed by the request) or whole nodes of 4 H100
#     (--gpus-per-node=4 --cpus-per-task=96 --mem=0). No other GPU count, no MIG.
#   - 15 min to 24h; debug partition: --partition=debug (1 GPU 2h, 4 GPUs 30 min).
#   - compute nodes have NO internet and can only write to scratch (not $HOME); $SLURM_TMPDIR
#     is a RAM disk. The environment comes from the Alliance wheelhouse (CVMFS, offline).
#     For code or data from the internet, see trillium-gpu_offline_example.json (tri-dm1).
#   - results: ./ is the bujang job folder, output/ comes back to your machine with it.
#
# Change: --account (per user), the resources, the arguments (packages, training settings), train.py.

# ---- Arguments
# Alliance software environment: module load StdEnv/<version>
export STDENV_VERSION=2023
# python module of that environment (module spider python lists them)
export PYTHON_VERSION=3.11
# packages installed from the Alliance wheelhouse, space separated
export PACKAGES=torch
# training steps (train.py)
export STEPS=200
# batch size per process (train.py)
export BATCH_SIZE=256
# learning rate of the SGD optimizer (train.py)
export LEARNING_RATE=0.01

# {START}
set -euo pipefail

# ---- Script
# --- environment: on each node, a virtualenv on the node's local disk ($SLURM_TMPDIR) built from
# the Alliance wheelhouse (pip --no-index: wheels built for the cluster, no internet needed) ---
setup_env() {
    type module >/dev/null 2>&1 || source /cvmfs/soft.computecanada.ca/config/profile/bash.sh
    module load StdEnv/"$STDENV_VERSION" python/"$PYTHON_VERSION"
    virtualenv --no-download --quiet "$SLURM_TMPDIR/env"
    source "$SLURM_TMPDIR/env/bin/activate"
    pip install --no-index --no-cache-dir --quiet --upgrade pip
    # shellcheck disable=SC2086  # PACKAGES is a list
    pip install --no-index --no-cache-dir --quiet $PACKAGES
    export XDG_CACHE_HOME="$SLURM_TMPDIR/cache"
}

# --- the training code: a tiny DDP model on random data, replace it with yours ---
cat > train.py <<'PY'
import os, time
import torch
import torch.distributed as dist

dist.init_process_group("nccl" if torch.cuda.is_available() else "gloo")
rank, world = dist.get_rank(), dist.get_world_size()
local = int(os.environ.get("LOCAL_RANK", 0))
device = torch.device("cuda", local) if torch.cuda.is_available() else torch.device("cpu")
if device.type == "cuda":
    torch.cuda.set_device(device)

model = torch.nn.Sequential(torch.nn.Linear(1024, 4096), torch.nn.ReLU(), torch.nn.Linear(4096, 10)).to(device)
model = torch.nn.parallel.DistributedDataParallel(model, device_ids=[local] if device.type == "cuda" else None)
opt = torch.optim.SGD(model.parameters(), lr=float(os.environ["LEARNING_RATE"]))
steps, batch = int(os.environ["STEPS"]), int(os.environ["BATCH_SIZE"])

start = time.time()
for step in range(steps):
    x = torch.randn(batch, 1024, device=device)
    y = torch.randint(0, 10, (batch,), device=device)
    loss = torch.nn.functional.cross_entropy(model(x), y)
    opt.zero_grad()
    loss.backward()
    opt.step()
    if rank == 0 and step % 50 == 0:
        print(f"step {step} loss {loss.item():.3f}", flush=True)
elapsed = time.time() - start

if rank == 0:
    os.makedirs("output", exist_ok=True)
    with open("output/result.txt", "w") as fp:
        fp.write(f"world_size={world}\ndevice={device.type}\nsteps={steps}\n")
        fp.write(f"samples_per_s={steps * batch * world / elapsed:.1f}\n")
    print(open("output/result.txt").read())
dist.destroy_process_group()
PY

# --- launch: one torchrun per node, one process per GPU (one per node without GPU) ---
# torchrun's rendezvous runs on the first node of the job. Port below the range of the
# bujang SOCKS proxy (20000-39999)
MASTER_ADDR=$(scontrol show hostnames "$SLURM_JOB_NODELIST" | head -n 1)
PYTHONUNBUFFERED=1
export MASTER_ADDR PYTHONUNBUFFERED
export MASTER_PORT=$((15000 + SLURM_JOB_ID % 5000))
export OMP_NUM_THREADS=${SLURM_CPUS_PER_TASK:-1}
export -f setup_env

echo "job $SLURM_JOB_ID: $SLURM_JOB_NUM_NODES node(s) $SLURM_JOB_NODELIST, rendezvous $MASTER_ADDR:$MASTER_PORT"
srun --nodes="$SLURM_JOB_NUM_NODES" --ntasks="$SLURM_JOB_NUM_NODES" --ntasks-per-node=1 bash -c '
    set -e
    setup_env
    NPROC=$(nvidia-smi -L 2>/dev/null | wc -l)
    [ "$NPROC" -gt 0 ] || NPROC=1
    echo "$(hostname): $NPROC process(es), $(python -c "import torch; print(torch.__version__)")"
    torchrun --nnodes="$SLURM_JOB_NUM_NODES" --nproc-per-node="$NPROC" \
        --rdzv-id="$SLURM_JOB_ID" --rdzv-backend=c10d --rdzv-endpoint="$MASTER_ADDR:$MASTER_PORT" \
        train.py
'

# {END}
