# --- jobrunner epilogue (local cluster): the bookkeeping runs on this machine, no ssh ---
__jr_epilogue() {
    __jr_rc=$?
    trap - EXIT
    BUJANG_EXIT_CODE=$__jr_rc BUJANG_SLURM_JOB_ID=${SLURM_JOB_ID:-} timeout 120 bash @JOB_DIR@/epilogue.sh || true
    exit $__jr_rc
}
trap __jr_epilogue EXIT
