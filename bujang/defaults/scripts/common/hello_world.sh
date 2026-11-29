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
#     directory of the job ($JR_JOB_DIR). log.stdout / log.stderr are written there, and
#     whatever the job writes to ./output/ comes back to your machine with the job folder.
#   - #SBATCH defaults: the profile picked in the UI is passed to sbatch on the command line,
#     and command line arguments win over the #SBATCH lines.
#   - secrets: {{ secrets.NAME }} is replaced by the secret NAME when the job is submitted
#     (Secrets in the UI); the uploaded script.sbatch holds the value, mind who can read it.
#
# Change: the #SBATCH lines (or pick a profile), and the commands at the end.
set -euo pipefail

echo "hello from $(hostname) at $(date -Is)"
echo "slurm job ${SLURM_JOB_ID:-none} on ${SLURM_JOB_NODELIST:-?}, bujang job ${JR_JOB_ID:-?}"
echo "working directory: $PWD"

mkdir -p output
{
    echo "host=$(hostname)"
    echo "slurm_job_id=${SLURM_JOB_ID:-}"
    echo "cpus=${SLURM_CPUS_PER_TASK:-1}"
    echo "date=$(date -Is)"
} > output/hello.txt
