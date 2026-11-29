#!/bin/bash
#SBATCH --job-name=job-array
#SBATCH --array=0-3
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:10:00
#SBATCH --open-mode=append
#
# Job array: one submission, N tasks that differ only by $SLURM_ARRAY_TASK_ID.
#
# Shows:
#   - --array=0-3 runs 4 tasks (add %2 to run at most 2 at a time: --array=0-3%2).
#   - every task shares the job folder: bujang sends all of them to log.stdout / log.stderr,
#     --open-mode=append keeps the lines of every task instead of the last one only.
#     Each task prefixes its lines and writes its own result file (output/task_<id>.txt).
#   - picking a setting per task from a list.
#
# Change: --array, SETTINGS in the arguments (one entry per task) and run_task.

# ---- Arguments
# one setting per task, space separated: task <i> of --array gets the i-th one
export SETTINGS="0.1 0.01 0.001 0.0001"

# {START}
set -euo pipefail

# ---- Script
read -ra SETTING_LIST <<< "$SETTINGS"
TASK=${SLURM_ARRAY_TASK_ID:-0}
VALUE=${SETTING_LIST[$TASK]:?no setting for task $TASK, check --array}

log() { echo "[task $TASK] $*"; }

run_task() {
    # replace with your work, e.g. python train.py --lr "$1"
    log "running with value $1 on $(hostname)"
    sleep 5
    echo "value=$1 host=$(hostname) date=$(date -Is)"
}

mkdir -p output
run_task "$VALUE" > "output/task_${TASK}.txt"
log "done: output/task_${TASK}.txt"

# {END}
