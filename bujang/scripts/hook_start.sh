# --- job folder and bookkeeping (it does not turn on tracing, nothing secret is printed) ---
export BUJANG_JOB_ID=@JOB_ID@
export BUJANG_JOB_DIR="$(eval echo @JOB_DIR@)"
# input/: the files attached at submission; output/: the results (synced back, served as artifacts)
export BUJANG_INPUT_DIR="$BUJANG_JOB_DIR/input" BUJANG_OUTPUT_DIR="$BUJANG_JOB_DIR/output"
# scratch space of the job on its node, not synced back (gone when the job ends)
export BUJANG_TMP_DIR="/tmp/${SLURM_JOB_ID:-$BUJANG_JOB_ID}"
# the files of the run kept on the cluster (code, data, environments), shared by the steps of a
# pipeline, outside the job folder: never synced back
export BUJANG_WORKSPACE_DIR="$(eval echo @WORKSPACE_DIR@)"
mkdir -p "$BUJANG_JOB_DIR/meta" "$BUJANG_OUTPUT_DIR" "$BUJANG_TMP_DIR" "$BUJANG_WORKSPACE_DIR" 2>/dev/null || true
# the names before the BUJANG_ prefix, for the scripts written with them
export JR_JOB_ID="$BUJANG_JOB_ID" JR_JOB_DIR="$BUJANG_JOB_DIR" JR_INPUT_DIR="$BUJANG_INPUT_DIR" \
    JR_OUTPUT_DIR="$BUJANG_OUTPUT_DIR"
# scontrol snapshot of the job: meta/job_info.json (the job entry, like the local meta/info.json)
# with jq, the raw `scontrol show job --json` output in meta/job_info.raw.json without it.
# Best effort, it never fails the job.
__jr_job_info() {
    [ -n "${SLURM_JOB_ID:-}" ] || return 0
    if command -v jq >/dev/null 2>&1; then
        scontrol show job --json "$SLURM_JOB_ID" 2>/dev/null | jq '.jobs[0]' > "$BUJANG_JOB_DIR/meta/job_info.json.tmp" 2>/dev/null \
            && mv -f "$BUJANG_JOB_DIR/meta/job_info.json.tmp" "$BUJANG_JOB_DIR/meta/job_info.json"
    else
        scontrol show job --json "$SLURM_JOB_ID" > "$BUJANG_JOB_DIR/meta/job_info.raw.json" 2>/dev/null
    fi
    rm -f "$BUJANG_JOB_DIR/meta/job_info.json.tmp" 2>/dev/null
    return 0
}
__jr_job_info || true
