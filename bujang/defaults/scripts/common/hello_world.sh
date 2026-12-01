#!/bin/bash
#SBATCH --job-name=hello-world
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=0:05:00
#
# Hello world: the smallest job bujang can run, on any cluster.
#
# Shows:
#   - the job folder: bujang submits from <remote_folder>/<job id>/, which is the working
#     directory of the job ($BUJANG_JOB_DIR). log.stdout / log.stderr are written there, and
#     whatever the job writes to ./output/ comes back to your machine with the job folder.
#   - #SBATCH defaults: the profile picked in the UI is passed to sbatch on the command line,
#     and command line arguments win over the #SBATCH lines.
#   - secrets: write {{ secrets.<NAME> }} (double braces) to have the secret <NAME> filled in at submit
#     (Secrets in the UI); the uploaded script.sbatch holds the value, mind who can read it.
#     Set them in the arguments section, above `# {START}` and before any `set -x`, so their
#     value is not traced.
#   - `# {START}` / `# {END}`: bujang puts its bookkeeping there when the job is submitted.
#     START exports $BUJANG_JOB_ID / $BUJANG_JOB_DIR, snapshots the job (meta/job_info.json) and sets
#     the exit hook; END snapshots it again and writes meta/end.txt. END is only reached when
#     the script gets there: the exit hook (epilogue) runs in every case.
#
# Change: the #SBATCH lines (or pick a profile), and the commands at the end. Settings go in the
# arguments section (# ---- Arguments): the UI shows them as a form.

# ---- Arguments
# none: this example takes no arguments. Add yours here, one `export` line each, a comment above it

# {START}
set -euo pipefail

# ---- Script
echo "hello from $(hostname) at $(date -Is)"
echo "slurm job ${SLURM_JOB_ID:-none} on ${SLURM_JOB_NODELIST:-?}, bujang job ${BUJANG_JOB_ID:-?}"
echo "working directory: $PWD"

mkdir -p output
{
    echo "host=$(hostname)"
    echo "slurm_job_id=${SLURM_JOB_ID:-}"
    echo "cpus=${SLURM_CPUS_PER_TASK:-1}"
    echo "date=$(date -Is)"
} > output/hello.txt

# {END}
