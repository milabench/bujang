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
