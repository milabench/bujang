#!/bin/bash
#SBATCH --partition=gpubase_bynode_b0
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-task=b200:1
#SBATCH --cpus-per-task=14
#SBATCH --mem=240G
#SBATCH --time=1:00:00
#
# Lynx - a PyTorch GPU job: DistributedDataParallel on one or several nodes.
#
# Shows:
#   - the #SBATCH defaults for this cluster. The profile picked in the UI is passed to sbatch on
#     the command line and wins over these lines.
#   - no default partition: B200 nodes (8 GPUs) gpubase_bynode_b0, RTX PRO 6000 gpubase_main_rtx
#     (--gpus-per-task=rtx:1). 1 B200 = 14 cores / 240G (profile lynx/b200/1x1xB200).
#   - compute nodes have NO internet: python and the packages are installed beforehand on the
#     login node, on scratch ($HOME/myscratch), see setup_env below.
#   - results: ./ is the bujang job folder, output/ comes back to your machine with it.
#
# Change: the resources, the arguments (VENV, training settings), train.py.

# ---- Arguments
# virtualenv prepared on the login node: relative to $HOME, or absolute
export VENV=myscratch/venvs/torch
# training steps (train.py)
export STEPS=200
# batch size per process (train.py)
export BATCH_SIZE=256
# learning rate of the SGD optimizer (train.py)
export LEARNING_RATE=0.01

# {START}
set -euo pipefail

# ---- Script
# --- environment: the compute nodes have NO internet and no module system for python: use a
# virtualenv prepared once on the login node, on scratch (shared with the compute nodes).
# On lynx1 (or with lynx_offline_example.json, which does it for you):
#   export UV_PYTHON_INSTALL_DIR=$HOME/myscratch/uv/python
#   uv venv --python 3.12 --python-preference only-managed $HOME/myscratch/venvs/torch
#   uv pip install --python $HOME/myscratch/venvs/torch/bin/python torch
[[ $VENV = /* ]] || VENV=$HOME/$VENV
if [ ! -x "$VENV/bin/python" ]; then
    echo "error: no virtualenv at $VENV, create it on the login node first (see above)" >&2
    exit 1
fi
setup_env() {
    source "$VENV/bin/activate"
    export XDG_CACHE_HOME="${SLURM_TMPDIR:-/tmp}/cache"
    HF_HUB_OFFLINE=1 PIP_NO_INDEX=1 UV_OFFLINE=1
    export HF_HUB_OFFLINE PIP_NO_INDEX UV_OFFLINE
}
export VENV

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
