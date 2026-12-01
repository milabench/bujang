# --- end of the script: only reached when it gets here (not under `set -e` after a failure,
# the EXIT trap / epilogue is what always runs) ---
__jr_job_info 2>/dev/null || true
date -Is > "$BUJANG_JOB_DIR/meta/end.txt" 2>/dev/null || true
