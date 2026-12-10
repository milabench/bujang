# --- jobrunner pipeline ---
export BUJANG_PIPELINE_ID=@PIPELINE_ID@
export BUJANG_PIPELINE_NAME=@PIPELINE_NAME@
export BUJANG_PIPELINE_STEP=@PIPELINE_STEP@
export BUJANG_PIPELINE_LOG="$(eval echo @PIPELINE_LOG@)"
echo "$(date -Is) [$BUJANG_PIPELINE_STEP] started on $(hostname -s)${SLURM_JOB_ID:+ (slurm $SLURM_JOB_ID)}" >> "$BUJANG_PIPELINE_LOG" 2>/dev/null || true
