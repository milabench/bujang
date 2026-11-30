# --- job folder and bookkeeping (it does not turn on tracing, nothing secret is printed) ---
export JR_JOB_ID=@JOB_ID@
export JR_JOB_DIR="$(eval echo @JOB_DIR@)"
# input/: the files attached at submission; output/: the results (synced back, served as artifacts)
export JR_INPUT_DIR="$JR_JOB_DIR/input" JR_OUTPUT_DIR="$JR_JOB_DIR/output"
mkdir -p "$JR_JOB_DIR/meta" "$JR_OUTPUT_DIR" 2>/dev/null || true
# scontrol snapshot of the job: meta/job_info.json (the job entry, like the local meta/info.json)
# with jq, the raw `scontrol show job --json` output in meta/job_info.raw.json without it.
# Best effort, it never fails the job.
__jr_job_info() {
    [ -n "${SLURM_JOB_ID:-}" ] || return 0
    if command -v jq >/dev/null 2>&1; then
        scontrol show job --json "$SLURM_JOB_ID" 2>/dev/null | jq '.jobs[0]' > "$JR_JOB_DIR/meta/job_info.json.tmp" 2>/dev/null \
            && mv -f "$JR_JOB_DIR/meta/job_info.json.tmp" "$JR_JOB_DIR/meta/job_info.json"
    else
        scontrol show job --json "$SLURM_JOB_ID" > "$JR_JOB_DIR/meta/job_info.raw.json" 2>/dev/null
    fi
    rm -f "$JR_JOB_DIR/meta/job_info.json.tmp" 2>/dev/null
    return 0
}
__jr_job_info || true
