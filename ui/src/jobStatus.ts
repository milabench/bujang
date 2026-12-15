/**
 * The color of a job state (Chakra color palette name), the same on every page: the badge of the jobs
 * list, the job page, the steps of a pipeline. Completed is green, every other kind of state has its own.
 */

/** slurm's short state codes (squeue %t) */
const SHORT: Record<string, string> = {
    CD: 'COMPLETED', R: 'RUNNING', PD: 'PENDING', F: 'FAILED', CA: 'CANCELLED', TO: 'TIMEOUT',
    CG: 'COMPLETING', CF: 'CONFIGURING', S: 'SUSPENDED', RQ: 'REQUEUED', PR: 'PREEMPTED',
    NF: 'NODE_FAIL', BF: 'BOOT_FAIL', OOM: 'OUT_OF_MEMORY', DL: 'DEADLINE',
};

const PALETTE: Record<string, string> = {
    COMPLETED: 'green',
    // running
    RUNNING: 'blue', COMPLETING: 'blue', CONFIGURING: 'blue',
    // waiting for resources
    PENDING: 'yellow', STARTING: 'yellow', SUBMITTED: 'yellow',
    // waiting for something else (a release, a requeue)
    HELD: 'orange', REQUEUED: 'orange', SUSPENDED: 'orange',
    // failed
    FAILED: 'red', NODE_FAIL: 'red', BOOT_FAIL: 'red', OUT_OF_MEMORY: 'red', DEPENDENCY_FAILED: 'red', LOST: 'red',
    // ran out of time
    TIMEOUT: 'pink', DEADLINE: 'pink',
    // taken away by the scheduler
    PREEMPTED: 'purple',
    CANCELLED: 'gray',
};

export const statusPalette = (status?: string | null): string => {
    const upper = (status ?? '').toUpperCase().trim();
    return PALETTE[SHORT[upper] ?? upper] ?? 'gray';
};

/**
 * The order of the states when the jobs are sorted by status: what needs attention first (running, then
 * waiting), then what ended badly, then what was cancelled, then what completed. Unknown states before completed.
 */
const RANK: Record<string, number> = {
    RUNNING: 0, COMPLETING: 0, CONFIGURING: 0,
    PENDING: 1, STARTING: 1, SUBMITTED: 1,
    HELD: 2, REQUEUED: 2, SUSPENDED: 2,
    FAILED: 3, NODE_FAIL: 3, BOOT_FAIL: 3, OUT_OF_MEMORY: 3, DEPENDENCY_FAILED: 3, LOST: 3,
    TIMEOUT: 3, DEADLINE: 3, PREEMPTED: 3,
    CANCELLED: 4,
    COMPLETED: 6,
};
const UNKNOWN_RANK = 5;

export const statusRank = (status?: string | null): number => {
    const upper = (status ?? '').toUpperCase().trim();
    // sacct writes "CANCELLED by 1234"
    const state = SHORT[upper] ?? upper.split(/\s/)[0];
    return RANK[state] ?? UNKNOWN_RANK;
};
