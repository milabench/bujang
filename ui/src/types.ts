// Types for the bujang /api/slurm/* HTTP API.

export interface ApiError {
    message: string;
    status: number;
}


// Slurm-related types
export interface SlurmJob {
    job_id: string | null;
    jr_job_id?: string | null;
    /** Submitted by an agent through the MCP server */
    agent?: AgentTag | null;
    created_at?: string;
    partition?: string;
    name?: string;
    job_name?: string;
    user?: string;
    user_name?: string;
    status?: string;
    state?: string;
    job_state?: string[];
    state_reason?: string;
    state_description?: string;
    time?: string;
    time_limit?: {
        number: number,
        set: boolean,
        infinite: boolean
    };
    elapsed?: string;
    nodes?: string;
    nodelist?: string;
    node_list?: string;
    account?: string;
    alloccpus?: string;
    exit_code?: string;
    raw_line?: string;
    start_time?: {
        number: number;
        set: boolean;
        infinite: boolean;
    };
    end_time?: {
        number: number;
        set: boolean;
        infinite: boolean;
    };
    submit_time?: {
        number: number;
        set: boolean;
        infinite: boolean;
    };
}

/** A Slurm numeric field as returned by the Slurm REST API (`scontrol`-style). */
export interface SlurmNumericField {
    number: number;
    set: boolean;
    infinite: boolean;
}

export interface SlurmJobResourceNode {
    memory_allocated?: number;
    [key: string]: unknown;
}

export interface SlurmJobResources {
    allocated_nodes?: SlurmJobResourceNode[];
    [key: string]: unknown;
}

/**
 * Detailed job info as returned by `getSlurmJobInfo` — a passthrough of the
 * Slurm REST API's `scontrol show job` response, richer than `SlurmJob`.
 */
export interface SlurmJobDetail {
    job_id?: string;
    name?: string;
    job_state?: string[];
    partition?: string;
    user_name?: string;
    account?: string;
    qos?: string;
    priority?: SlurmNumericField;
    node_count?: SlurmNumericField;
    nodes?: string;
    tasks?: SlurmNumericField;
    cpus?: SlurmNumericField;
    cpus_per_task?: SlurmNumericField;
    tasks_per_node?: SlurmNumericField;
    memory_per_node?: SlurmNumericField;
    tres_alloc_str?: string;
    submit_time?: SlurmNumericField;
    start_time?: SlurmNumericField;
    end_time?: SlurmNumericField;
    eligible_time?: SlurmNumericField;
    accrue_time?: SlurmNumericField;
    time_limit?: SlurmNumericField;
    command?: string;
    current_working_directory?: string;
    standard_output?: string;
    standard_error?: string;
    comment?: string;
    exit_code?: { return_code?: SlurmNumericField; [key: string]: unknown };
    restart_cnt?: number;
    state_reason?: string;
    elapsed?: string;
    time?: string;
    gres_detail?: string[] | string;
    job_resources?: SlurmJobResources;
    [key: string]: unknown;
}

export interface SlurmJobsResponse {
    active_jobs: SlurmJob[];
    completed_jobs: SlurmJob[];
}

export interface SlurmJobSubmitRequest {
    script: string;
    job_name?: string;
    sbatch_args?: string[];
    // Script arguments extracted from export statements
    script_args?: Record<string, string>;
    // Individual parameters for backward compatibility
    partition?: string;
    nodes?: number;
    ntasks?: number;
    cpus_per_task?: number;
    mem?: string;
    time_limit?: string;
    gpus_per_task?: string;
    ntasks_per_node?: number;
    exclusive?: boolean;
    export?: string;
    nodelist?: string;
    dependency?: [string, string][]
}

export interface SlurmJobSubmitResponse {
    success: boolean;
    job_id?: string;
    jr_job_id?: string;
    message?: string;
    error?: string;
}


export interface SlurmJobLogs {
    job_info: Record<string, string>;
    stdout: string;
    stderr: string;
}

export interface SlurmJobLogResponse {
    data: string;
    size: number;
}

export interface SlurmJobData {
    job_id: string;
    work_dir: string;
    data_files: string[];
}

export interface SlurmClusterStatus {
    status: 'online' | 'offline';
    reason?: string;
}

export interface SlurmJobStatusResponse {
    status: string;
}

export interface SlurmJobAccounting {
    job_id: number;
    account: string;
    state: {
        current: string[];
        reason: string;
    };
    derived_exit_code: {
        status: string[];
        return_code: {
            set: boolean;
            infinite: boolean;
            number: number;
        };
        signal: {
            id: {
                set: boolean;
                infinite: boolean;
                number: number;
            };
            name: string;
        };
    };
    exit_code: {
        status: string[];
        return_code: {
            set: boolean;
            infinite: boolean;
            number: number;
        };
        signal: {
            id: {
                set: boolean;
                infinite: boolean;
                number: number;
            };
            name: string;
        };
    };
    time: {
        elapsed: number;
        eligible: number;
        end: number;
        start: number;
        submission: number;
        suspended: number;
        limit: {
            set: boolean;
            infinite: boolean;
            number: number;
        };
    };
    name: string;
    partition: string;
    nodes: string;
    user: string;
    [key: string]: unknown; // For additional fields that might be present
}

export interface PersitedJobInfo {
    name: string;
    cluster?: string;
    creation_time: string;
    last_modified: string;
    last_accessed: string;
    freshness: number;
    info: SlurmJob;
    acc: SlurmJobAccounting;
    /** Submitted by an agent through the MCP server */
    agent?: AgentTag | null;
}

export interface SlurmPartition {
    partition: string;
    allocated: string;
    nodes: string;
    state: string;
    nodelist: string;
}

export interface SlurmNode {
    hostname: string;
    partition: string;
    state: string;
    cpus: string;
    memory: string;
    gres: string;
}

export interface SlurmClusterInfo {
    partitions: SlurmPartition[];
    nodes: SlurmNode[];
}

export interface SlurmTemplate {
    template: string;
    description: string;
}

export interface SlurmProfile {
    name: string;
    cluster?: string;
    // Node type of the cluster this profile (chunk) requests
    node?: string;
    description: string;
    sbatch_args: string[];
    parsed_args: {
        job_name?: string;
        partition?: string;
        nodes?: number;
        ntasks?: number;
        cpus_per_task?: number;
        mem?: string;
        time_limit?: string;
        gpus_per_task?: string;
        ntasks_per_node?: number;
        exclusive?: boolean;
        export?: string;
        nodelist?: string;
        // sbatch arguments without a form field (--gpus, --tmp, ...)
        extra?: string[];
    };
    // "slurm" (sbatch) or "ssh" (runs over ssh on one of `hosts`, outside of Slurm, e.g. data mover nodes)
    executor?: 'slurm' | 'ssh';
    hosts?: string[];
}

export interface SlurmProfileSaveRequest {
    name: string;
    description?: string;
    sbatch_args: string[];
}

// Pipeline-related types
export interface PipelineJob {
    type: 'job';
    script: string;
    // "<cluster>/<profile name>", profile names repeat between clusters
    profile: string;
    // environment variables exported before the script runs (same script, other settings)
    env?: Record<string, string>;
    // slurm steps: SOCKS proxy to the login node, unset: the cluster's `proxy` setting
    proxy?: boolean;
    job_id?: string;
    slurm_jobid?: string;
    // set once the pipeline is submitted
    cluster?: string;
    executor?: 'slurm' | 'ssh';
    host?: string;
}

/** Response of a pipeline run: submitted in the background, follow it with its run id */
export interface PipelineRunResponse {
    success: boolean;
    run_id: string;
    name: string;
}

/** submitting: the jobs are being submitted; failed: the submission failed (nothing runs) */
export type PipelineSubmissionStatus = 'submitting' | 'submitted' | 'failed';

/** A pipeline run in the list of runs */
export interface PipelineRunSummary {
    run_id: string;
    name: string;
    started: number;
    status: PipelineSubmissionStatus;
    error?: string | null;
}

/** A step of a run with its current state (sacct/squeue state, HELD, or the ssh step state) */
export interface PipelineRunStep extends PipelineJob {
    step?: string;
    after?: string[];
    held?: boolean;
    state?: string;
}

/** Progress of a run */
export interface PipelineRunStatus {
    run_id: string;
    name?: string | null;
    status: PipelineSubmissionStatus;
    error?: string | null;
    // once submitted
    state?: 'running' | 'failing' | 'failed' | 'completed' | 'unknown';
    steps?: PipelineRunStep[];
    log?: string;
}

export interface PipelineSequential {
    type: 'sequential';
    name: string;
    jobs: PipelineNode[];
}

export interface PipelineParallel {
    type: 'parallel';
    name: string;
    jobs: PipelineNode[];
}

export interface Pipeline {
    type: 'pipeline';
    name: string;
    // what the pipeline does, what to change
    description?: string;
    definition: PipelineNode;
    job_id?: string;
}

export type PipelineNode = PipelineJob | PipelineSequential | PipelineParallel;

export interface PipelineRun {
    id: string;
    name: string;
    status: 'pending' | 'running' | 'completed' | 'failed';
    created_at: string;
    started_at?: string;
    completed_at?: string;
    pipeline: Pipeline;
    jobs: PipelineJobStatus[];
}

export interface PipelineJobStatus {
    job_id: string;
    slurm_jobid?: string;
    name: string;
    status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled';
    started_at?: string;
    completed_at?: string;
    dependencies?: string[];
}

export interface PipelineTemplate {
    name: string;
    description: string;
    pipeline: Pipeline;
}

/** Payload sent to persist a pipeline as a reusable template file. */
export interface PipelineTemplatePayload {
    name: string;
    type: 'pipeline';
    definition: PipelineNode;
    job_id: string | null;
}

export interface PipelineCreateRequest {
    name: string;
    pipeline: Pipeline;
}

export interface PipelineRunRequest {
    pipeline_id: string;
    name?: string;
}

export interface PipelineListResponse {
    pipelines: Pipeline[];
}

export interface PipelineRunsResponse {
    runs: PipelineRun[];
}

// Push-related types
export interface PushFolderResponse {
    status: "OK";
    success: string[];
    failures: Array<[string, string]>;
}

export interface EarlySyncResponse {
    status: "ok" | "notok";
}


// Scheduled Slurm Jobs
export interface ScheduledJob {
    _id: number;
    name: string;
    enabled: boolean;
    cron_expression: string;
    cluster: string;
    script: string;
    sbatch_args: string[];
    job_name_prefix: string | null;
    created_time: string | null;
    modified_time: string | null;
    last_run_time: string | null;
    last_job_id: string | null;
    next_run_time: string | null;
    // Which scripts/slurm template this job's script was loaded from, if
    // any, and whether that file has since changed (computed server-side).
    source_template: string | null;
    source_template_hash: string | null;
    outdated?: boolean;
    template_missing?: boolean;
}

export interface ScheduledJobTemplateDiff {
    source_template: string;
    current_script: string;
    latest_script: string;
    outdated: boolean;
}

export interface ScheduledJobRun {
    _id: number;
    scheduled_job_id: number;
    jr_job_id: string | null;
    slurm_job_id: string | null;
    submitted_at: string | null;
    status: string;
    error: string | null;
}


// ── Agents (MCP server) ─────────────────────────────────────────────

export interface AgentTag {
    session: string;
    agent: string;
    tool?: string | null;
    reason?: string | null;
    job_id?: string | null;
    ts?: number;
}

export interface AgentEvent {
    id: string;
    ts: number;
    session: string;
    agent: string;
    kind: 'call' | 'note';
    tool?: string | null;
    reason?: string | null;
    // call
    method?: string;
    path?: string;
    request?: Record<string, unknown> | null;
    status?: number;
    ok?: boolean;
    write?: boolean;
    result?: Record<string, unknown> | null;
    duration_ms?: number;
    // note
    level?: 'plan' | 'progress' | 'finding' | 'question' | 'warning' | 'info';
    message?: string;
    jobs?: string[];
}

export interface AgentSession {
    session: string;
    agent: string;
    started: number;
    last: number;
    calls: number;
    writes: number;
    errors: number;
    notes: number;
    jobs: { jr_job_id: string; job_id: string | null }[];
    pipelines: string[];
    last_note: string | null;
}
