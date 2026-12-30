// Types for the bujang /api/slurm/* HTTP API.

export interface ApiError {
    message: string;
    status: number;
}


// Slurm-related types
export interface SlurmJob {
    job_id: string | null;
    jr_job_id?: string | null;
    /** The cluster whose squeue listed the job (GET /jobs) */
    cluster?: string;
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
    /** the template the script came from (meta/template.txt: the script of the Overview layouts) */
    template?: string;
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

/** A file attached to a submission: lands in <job folder>/input/<name> ($BUJANG_INPUT_DIR). */
export interface JobAttachment {
    /** Relative path, sub folders allowed (data/train.csv). */
    name: string;
    /** base64 */
    content: string;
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
    /** pending jobs: the squeue reason (JobHeldUser, Dependency, Resources, ...) */
    reason?: string;
    /** pending and held (--hold): waits for `scontrol release` */
    held?: boolean;
    /** pending jobs: squeue %Q (pending jobs start highest first) and %y */
    priority?: number;
    nice?: number;
}

/** POST /jobs/<id>/refresh: the job folder rsynced from the login node and its state asked now */
export interface JobRefreshResponse extends SlurmJobStatusResponse {
    /** false: the rsync failed or the cluster is not reachable, the local copy is shown (why in error) */
    synced: boolean;
    error?: string;
    /** the Slurm id, null for an ssh step or a job sbatch never gave one */
    job_id?: string | null;
}

/** DELETE /jobs/<id>: a job without a Slurm job, removed here and on its cluster */
export interface JobDeleteResponse {
    deleted: string;
    local: string;
    remote: string;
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
    /** BUJANG_JOB_LABEL of the script (or the label given at submission), resolved: meta/label.txt */
    label?: string | null;
    cluster?: string;
    creation_time: string;
    last_modified: string;
    last_accessed: string;
    freshness: number;
    info: SlurmJob;
    acc: SlurmJobAccounting;
    /** Submitted by an agent through the MCP server */
    agent?: AgentTag | null;
    /** Marked important by the user */
    important?: boolean;
    /** The manual groups of the job (groups/<group>/<job id>) */
    groups?: string[];
    /** A step of a pipeline run: the run, and the saved pipeline it was started from (else the run's name) */
    pipeline?: { run_id: string; name: string } | null;
}

/** GET/POST /jobs/<jr>/marks: whether a job is important, its groups, every group, git */
export interface JobMarks {
    jr_job_id: string;
    important: boolean;
    groups: string[];
    /** every group known, with its number of jobs */
    all_groups: Record<string, number>;
    /** the local cache is in a git repository: the job folder can be committed */
    git: boolean;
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

/** A Slurm time limit in minutes, "infinite", or null when the partition sets none. */
export type SinfoTime = number | 'infinite' | null;

/** One partition of a cluster, from its last `sinfo --json`. */
export interface SinfoPartition {
    name: string;
    /** UP, DOWN, ... */
    state: string | null;
    nodes: number;
    /** nodes per state (the first state Slurm gives: IDLE, MIXED, ALLOCATED, DOWN, ...) */
    states: Record<string, number>;
    /** nodes that cannot run jobs (DOWN, DRAIN, NOT_RESPONDING, ...) */
    unavailable: number;
    cpus: number;
    cpus_allocated: number;
    cpus_idle: number;
    /** GRES by type, summed over the nodes: {"gpu:a100l": 32} */
    gres: Record<string, number>;
    /** GRES in use by type (scontrol show nodes); null until the nodes were asked */
    gres_used: Record<string, number> | null;
    /** memory of its nodes and allocated, MB (scontrol show nodes); null until asked */
    memory_total_mb: number | null;
    memory_allocated_mb: number | null;
    /** memory of its largest node, MB */
    memory_mb: number | null;
    default_time: SinfoTime;
    time_limit: SinfoTime;
}

/** One GRES type of a kind of node: a GPU model, or a MIG slice size ("3g.40gb"). */
export interface GpuKind {
    type: string;
    per_node: number;
    total: number;
    allocated: number;
    /** unallocated, on nodes that can run jobs */
    free: number;
    /** unallocated, on nodes that cannot (down, drained, ...) */
    unavailable: number;
}

/** The nodes of one kind (the GPUs they have; scontrol show nodes), each node counted once. */
export interface GpuDigest {
    /** "a100l", "h100_80gb_hbm3 MIG"; null: the nodes without a GPU */
    type: string | null;
    /** GPUs split with MIG: `kinds` are slices, `gpus` the physical GPUs (7 compute slices each) */
    mig: boolean;
    nodes: number;
    /** nodes that cannot run jobs (down, drained, ...) */
    nodes_unavailable: number;
    /** usable nodes with nothing allocated */
    nodes_free: number;
    /** physical GPUs */
    gpus: number;
    cpus: number;
    cpus_allocated: number;
    memory_total_mb: number;
    memory_allocated_mb: number;
    /** one node */
    node_gpus: number;
    node_cpus: number;
    node_memory_mb: number;
    kinds: GpuKind[];
}

/** GET /clusters/<name>/sinfo, POST /clusters/<name>/sinfo/refresh */
export interface ClusterSinfo {
    cluster: string;
    /** when sinfo was asked (partition limits; epoch s); null: never */
    as_of: number | null;
    /** when scontrol show nodes was asked (what is allocated); null: never */
    usage_as_of: number | null;
    /** the server is asking the cluster in the background: poll again */
    refreshing: boolean;
    /** Slurm version */
    version: string | null;
    partitions: SinfoPartition[];
    /** the cluster as a whole, a node in two partitions counted once */
    total: {
        nodes: number;
        states: Record<string, number>;
        unavailable: number;
        cpus: number;
        cpus_allocated: number;
        gres: Record<string, number>;
        gres_used: Record<string, number> | null;
        memory_total_mb: number | null;
        memory_allocated_mb: number | null;
    } | null;
    /** by GPU type; null until the nodes were asked */
    gpus: GpuDigest[] | null;
    /** the nodes that cannot run jobs, and why */
    unavailable: { node: string; states: string[]; reason: string; partitions: string[] }[];
    /** refresh only: why the cluster was not asked or did not answer (the last answer is kept) */
    error?: string;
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
    /** label template ("train lr={LR}"): names the job, wins over its group's and the script's BUJANG_JOB_LABEL */
    label?: string;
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
    /** the saved pipeline it was started from (null for a definition sent as is) */
    template?: string | null;
}

/** submitting: the jobs are being submitted; failed: the submission failed (nothing runs) */
export type PipelineSubmissionStatus = 'submitting' | 'submitted' | 'failed';

/** State of the jobs of a submitted run */
export type PipelineRunState = 'running' | 'failing' | 'failed' | 'completed' | 'unknown';

/** A pipeline run in the list of runs */
export interface PipelineRunSummary {
    run_id: string;
    name: string;
    /** the saved pipeline it was started from; runs older than this field have none */
    template?: string | null;
    /** the clusters its steps ran on */
    clusters?: string[];
    started: number;
    status: PipelineSubmissionStatus;
    error?: string | null;
    /** last known state of its jobs (saved each time its progress is read), null when never read */
    state?: PipelineRunState | null;
    /** when `state` was read (epoch seconds) */
    checked?: number | null;
    /** Started by an agent through the MCP server */
    agent?: AgentTag | null;
}

/** A step of a run with its current state (sacct/squeue state, HELD, or the ssh step state) */
export interface PipelineRunStep extends PipelineJob {
    step?: string;
    /** the resolved label of the job (`label` is the template) */
    job_label?: string;
    /** the value of the sweep variable of its parallel group (what tells it apart from its siblings) */
    sweep?: string;
    /** the env variable `sweep` is the value of */
    sweep_key?: string;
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
    state?: PipelineRunState;
    steps?: PipelineRunStep[];
    log?: string;
    /** the definition the run was started with (the saved pipeline may have changed since) */
    definition?: PipelineNode | null;
    /** Started by an agent through the MCP server */
    agent?: AgentTag | null;
}

export interface PipelineSequential {
    type: 'sequential';
    name: string;
    jobs: PipelineNode[];
    /** label template of the jobs under it, resolved with each job's arguments */
    label?: string;
}

export interface PipelineParallel {
    type: 'parallel';
    name: string;
    jobs: PipelineNode[];
    /** display only: the env variable that tells the children apart (e.g. ARGS), shown instead of their script */
    sweep?: string;
    /** label template of the jobs under it, resolved with each job's arguments */
    label?: string;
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
    description?: string;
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
    /** Why the rsync from the compute node failed (its stderr), when it ran */
    error?: string | null;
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
    /** a saved pipeline the schedule starts instead of submitting `script` (cluster, sbatch_args unused) */
    pipeline: string | null;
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

// ─── Settings (/settings routes) ───────────────────────────────────

/** Where a value comes from: env var, a config source (plugin / user file), the default or the host's code. */
export interface SettingsOrigin {
    kind: 'env' | 'default' | 'code' | 'workdir' | 'plugin' | 'user' | 'explicit' | 'defaults' | string;
    name: string;
    path: string | null;
}

/** One editable field of the user file (local_cache, workdir, database_url, show_examples). */
export interface SettingsField<T = string> {
    /** Value the running server uses (database_url: password masked). */
    value: T | null;
    /** Value in the user file, null when absent. */
    file: T | null;
    origin: SettingsOrigin;
    /** Name of the BUJANG_* variable when it is set (it wins over the file). */
    env: string | null;
    /** Something above the user file sets it (env, code, another source): the file has no effect. */
    overridden: boolean;
    /** Only read at startup. */
    restart: boolean;
    /** The file differs from the running value and will apply after a restart. */
    pending: boolean;
    editable: boolean;
    reason: string | null;
}

export type SettingsFieldName = 'local_cache' | 'workdir' | 'database_url';

export type SettingsFields = Record<SettingsFieldName, SettingsField> & {
    show_examples: SettingsField<boolean>;
    /** Jobs page: the active and the persisted jobs in one table (false: one table each). */
    jobs_merged: SettingsField<boolean>;
    /** What the MCP server tells the agents when they connect (null: general.mcp.default_instructions). */
    mcp_instructions: SettingsField;
    /** The default layout of the Overview tab (null: the built-in one). */
    overview_layout: SettingsField<OverviewLayout>;
};

export interface SettingsCluster {
    name: string;
    ssh: string;
    remote_folder: string;
    origin: SettingsOrigin;
}

export interface SettingsDatabaseTable {
    name: string;
    exists: boolean;
    rows: number | null;
    /** What the table holds (known tables only). */
    description?: string | null;
}

/** A SQLite file of the local cache (state.db, fakeslurm.db). */
export interface SettingsLocalDatabase {
    name: string;
    path: string;
    description: string;
    exists: boolean;
    /** Bytes, with the -wal / -shm files. */
    size: number | null;
    tables: SettingsDatabaseTable[];
    error: string | null;
}

export interface SettingsDatabase {
    host_provided: boolean;
    kind: 'engine' | 'sessionmaker' | 'callable' | 'url' | null;
    /** Password masked. */
    url: string | null;
    backend: string | null;
    sqlite_path: string | null;
    host: string | null;
    name: string | null;
    editable: boolean;
    enabled: boolean;
    tables: SettingsDatabaseTable[];
    error: string | null;
    /** The SQLite files of the local cache, whatever the database above is. */
    local?: SettingsLocalDatabase[];
}

export interface SettingsMcp {
    /** Served by this app itself (bujang serve), at `path`. */
    mounted: boolean;
    path: string | null;
    /** Absolute URL the server knows (BUJANG_URL, BujangConfig.mcp_url, serve_in_background). */
    url: string | null;
    /** Turned off (--no-mcp). */
    disabled: boolean;
    /** The instructions sent to the agents when mcp_instructions is empty. */
    default_instructions: string;
}

export interface SettingsGeneral {
    version: string;
    plugins: { name: string; version: string | null; ssh_config: boolean }[];
    default_cluster: string | null;
    clusters: string[];
    server: { standalone: boolean; host: string | null; url: string | null };
    mcp: SettingsMcp;
}

export interface ConfigSourceInfo {
    kind: string;
    name: string;
    path: string | null;
}

export interface SettingsInfo {
    writable: boolean;
    read_only_reason: string | null;
    user_file: { path: string | null; exists: boolean; user_config_dir: string | null; error: string | null };
    fields: SettingsFields;
    secrets_file: string;
    clusters: SettingsCluster[];
    sources: {
        sources: ConfigSourceInfo[];
        plugins: { name: string; config_dir: string; version: string | null; ssh_config: string | null }[];
        clusters: Record<string, { source: ConfigSourceInfo; sources: ConfigSourceInfo[] }>;
        profiles: Record<string, { source: ConfigSourceInfo }>;
        scripts: string[];
    };
    database: SettingsDatabase;
    general: SettingsGeneral;
}

export interface SettingsUpdateResponse {
    written: { path: string; keys: string[] } | null;
    applied: string[];
    restart: string[];
    settings: SettingsInfo;
}

export interface SettingsSecret {
    name: string;
    source: 'file' | 'toml';
    /** An environment variable of the same name wins over the file. */
    env_shadowed: boolean;
}

export interface SettingsSecrets {
    secrets: SettingsSecret[];
    /** The .secrets file the set / delete routes write (null: secrets.toml is used). */
    file: string | null;
    editable: boolean;
    providers: { kind: string; name: string; available: boolean }[];
}

export interface SshPluginStatus {
    name: string;
    version: string | null;
    ssh_config: string;
    placeholders: string[];
    aliases: string[];
    installed: boolean;
    installed_version: string | null;
    up_to_date: boolean | null;
    /** Placeholder values remembered in the block. */
    values: Record<string, string>;
    line: number | null;
    duplicates: number;
    /** Placeholder values read in the user's own entries. */
    inferred: Record<string, string>;
    /** How each host merges with the user's entries. */
    hosts: SshHostMerge[];
}

/** Where the options of a host come from: the user's own entries win */
export interface SshHostMerge {
    alias: string;
    /** the alias of the user it is merged with (the same, or another one of the same machine), null: none */
    source: string | null;
    yours: Record<string, string>;
    plugin: Record<string, string>;
}

export interface SshSettings {
    file: string;
    default_file: string;
    exists: boolean;
    plugins: SshPluginStatus[];
    other_blocks: { name: string; version: string | null }[];
    error: string | null;
    writable: boolean;
}

export interface SshPlanRequest {
    file?: string;
    plugins?: string[];
    values?: Record<string, string>;
    dedupe?: boolean;
    /** Install / remove: the `base` of the preview; the server refuses when the file changed since. */
    base?: string;
}

export interface SshPlan {
    file: string;
    action: 'install' | 'remove';
    changed: boolean;
    diff: string;
    messages: string[];
    warnings: string[];
    aliases: string[];
    hosts: SshHostMerge[];
    base: string;
    // install / remove only
    backup?: string | null;
    written?: boolean;
    alias_failures?: string[];
}

export interface SshCheckResult {
    host: string;
    cluster: string;
    ok: boolean;
    ssh: 'ok' | 'auth' | 'hostkey' | 'dns' | 'timeout' | 'refused' | 'unreachable' | 'jump' | 'error' | '?';
    master: string;
    slurm: string;
    workdir: string;
    latency: number | null;
    remote_hostname: string | null;
    message: string;
    hints: string[];
}

export interface SshTestResponse {
    ok: boolean;
    timeout: number;
    file: string | null;
    results: SshCheckResult[];
}

/** An ssh login started from the UI (POST /ssh/login): ssh's prompts (MFA, password, host key) come back here */
export type SshLoginState = 'starting' | 'prompt' | 'waiting' | 'ok' | 'failed' | 'cancelled';

export interface SshLogin {
    id: string;
    host: string;
    cluster: string | null;
    state: SshLoginState;
    /** the prompt waiting for an answer (state "prompt") */
    prompt: string | null;
    /** secret: masked input; confirm: a yes / no question (host key) */
    kind: 'secret' | 'confirm' | null;
    /** what ssh printed so far: the instructions of the server (Duo menu, ...) */
    info: string[];
    message: string;
    prompts: number;
    started: number;
    finished: number | null;
}

/** GET /ssh/connections: the ssh hosts of the clusters and their shared connection (ControlMaster) */
export interface SshConnection {
    host: string;
    cluster: string;
    /** the login node of the cluster (else an ssh executor host: data mover) */
    login_node: boolean;
    /** open: connected; no: not connected; none: the ssh config keeps no shared connection for the host */
    master: 'open' | 'no' | 'none';
    login: SshLogin | null;
    /** the cluster has unfinished jobs: the syncs need a connection to it */
    active_jobs: boolean;
    /** without an open connection: what the last sync probe found (null: not probed) */
    reachable: boolean | null;
    reason: string | null;
}

export interface SshConnections {
    writable: boolean;
    read_only_reason: string | null;
    hosts: SshConnection[];
}

/** GET /update: the running version against the latest release on PyPI (checked once a day). */
export interface UpdateCheck {
    /** BUJANG_UPDATE_CHECK=0 turns the check off */
    enabled: boolean;
    current: string;
    latest: string | null;
    update_available: boolean;
    /** unix time of the last PyPI request */
    checked_at: number | null;
    error: string | null;
    install: { kind: 'editable' | 'uv-tool' | 'pip' | 'uv-pip' | 'unknown'; command: string[] | null; hint: string | null };
    /** POST /update works here (writable standalone server with a known installer) */
    can_update: boolean;
    reason: string | null;
    running: boolean;
}

/** POST /update */
export interface UpdateResult {
    success: boolean;
    command: string[];
    output: string;
    previous: string;
    installed?: string | null;
    /** the server stops and starts the new version */
    restarting?: boolean;
}

/** GET /organizers: per organizer folder (clusters, experiments, ...), its values and the jobs under each */
export interface OrganizerGroups {
    name: string;
    groups: { value: string; jobs: string[] }[];
}

/** One value of an organizer (an experiment, a group): its jobs and when they ran */
export interface OrganizerValue {
    value: string;
    /** how many jobs (pipeline runs and their steps count) */
    jobs: number;
    /** the oldest job folder (seconds) */
    first: number | null;
    /** the last change of one of its job folders (seconds) */
    last: number | null;
}

/** GET /organizers/<name>/values: a page of the values */
export interface OrganizerValuesPage {
    organizer: string;
    total: number;
    offset: number;
    limit: number;
    values: OrganizerValue[];
}

/** A code repository registered as a project: its jobs are linked into `target` (GET /projects) */
export interface Project {
    name: string;
    /** the repository on the machine of the bujang server */
    path: string;
    /** folder inside the repository, relative ("bujang") */
    folder: string;
    /** path/folder: the bujang folder of the project (its config, jobs/) */
    target: string;
    /** target/jobs: where the job links are */
    jobs_dir: string;
    /** its own scripts, pipelines and profiles, named "<project>:<name>" */
    templates: string[];
    pipelines: string[];
    profiles: string[];
    created: number | null;
    /** the repository folder exists */
    exists: boolean;
    /** it is a git repository */
    git: boolean;
    /** jobs tagged for the project (runs and their steps) */
    jobs: number;
    /** links in the repository folder */
    links: number;
}

export interface ProjectsInfo {
    projects: Project[];
    /** folder used when a registration gives none (the `project_folder` setting) */
    default_folder: string;
    /** false: the `projects` organizer is not loaded (the `organizers` setting), nothing is linked */
    enabled: boolean;
    /** registering and removing need a server that allows edits (settings_writable) */
    writable: boolean;
    /** script argument that tags a job too (export BUJANG_PROJECT=<name>) */
    argument: string;
}

/** POST /projects/sync: per project, the links added and removed (or the error) */
export type ProjectsSyncReport = Record<string, { added?: string[]; removed?: string[]; error?: string }>;

/** GET /jobs/<jr>/artifacts: the files of the artifact folders of a job (output/, runs/, results/) */
export interface JobArtifacts {
    jr_job_id: string;
    folders: string[];
    files: { path: string; size: number; mtime: number; media_type: string; report: boolean }[];
    truncated: boolean;
    /** HTML reports run sandboxed: their scripts cannot reach the bujang API */
    sandboxed: boolean;
}

/** A field of the rows of an event of a JSONL file (dotted name for nested values: gpudata.0.power) */
export interface JobDataField {
    name: string;
    type: 'number' | 'string' | 'boolean' | 'mixed';
    count: number;
    min?: number;
    max?: number;
    /** distinct values of a string field, null when there are too many */
    values?: string[] | null;
}

/** A row of a stats block: a number field of an event */
export interface StatsMetric {
    event: string;
    field: string;
    title?: string;
    /** comma separated fields: a row per value of them */
    by?: string;
}

/** A statistic of a stats block; busy: the total over the time from the first `start` to the last `end` */
export type StatName = 'total' | 'busy' | 'count' | 'mean' | 'std' | 'min' | 'median' | 'p95' | 'p99' | 'max';

/** A block of the Overview tab: the log view, the media of the artifact folders, or a chart (Vega-Lite) of one or several events */
export type OverviewBlock =
    | { kind: 'artifacts'; title?: string; files?: string }
    | { kind: 'files'; title?: string }
    | { kind: 'section'; title?: string; subtitle?: string; collapsed?: boolean }
    | { kind: 'health'; title?: string }
    | { kind: 'preview-row'; title?: string; step?: number | 'latest'; scale?: number; views?: string[]; glob?: string; folder?: string }
    | { kind: 'preview'; title?: string; view?: string; viewIndex?: number; step?: number | 'latest'; scale?: number; glob?: string; folder?: string }
    | { kind: 'preview-compare'; title?: string; view?: string; stepA?: number | 'earliest'; stepB?: number | 'latest'; scale?: number; glob?: string; folder?: string }
    /** a Markdown paragraph between the panels: what a reader needs in order to read the charts around it */
    | { kind: 'text'; title?: string; text: string; collapsed?: boolean }
    | { kind: 'stats'; title?: string; metrics?: StatsMetric[]; show?: StatName[] }
    /** a row per job: its arguments (`args`: their names; absent: the ones that differ), its state, the `metrics` */
    | { kind: 'compare'; title?: string; metrics?: CompareMetric[]; args?: string[] }
    | { kind: 'logs'; title?: string; levels?: string[]; files?: string }
    | {
        kind: 'chart';
        title?: string;
        /** comma separated events; the rows have theirs as `type` */
        event?: string;
        /** comma separated paths or globs, relative to the job folder */
        files?: string;
        /** Vega-Lite, its data the named dataset "rows"; else the builder fields below; neither: guessed */
        spec?: Record<string, unknown>;
        /** first x values left out, of each event of each file */
        skip?: number;
        mark?: string;
        x?: string;
        y?: string;
        aggregate?: string;
        color?: string;
        column?: string;
        row?: string;
        log_x?: boolean;
        log_y?: boolean;
        zero?: boolean;
    };

/** Blocks side by side, of the same width or of relative widths */
export interface ColumnsPanel {
    kind: 'columns';
    columns: OverviewBlock[][];
    widths?: number[];
}

/** A panel of the Overview tab: a block, or columns of blocks side by side */
export type OverviewPanel = OverviewBlock | ColumnsPanel;

export interface OverviewLayout {
    panels: OverviewPanel[];
}

/** A collection of jobs with an Overview of its own (the jobs compared): its organizer */
export type CollectionScope = 'experiments' | 'groups' | 'projects' | 'dashboards';

/** The Markdown note of a collection (GET /collections/<organizer>/<value>/notes) */
export interface CollectionNotes {
    organizer: CollectionScope;
    value: string;
    /** null when nothing has been written for this collection yet */
    markdown: string | null;
    /** the file it is kept in, null when there is no note */
    path: string | null;
    updated: number | null;
}

export interface DashboardMatchedJob {
    jr_job_id: string;
    slurm_id: string;
    name: string;
    label: string;
    state: string;
    created?: number | null;
}

export interface CustomDashboard {
    id: string;
    name: string;
    description: string;
    glob: string;
    jobs: string[];
    created?: number | null;
    updated?: number | null;
    matched_count: number;
    matched_jobs: DashboardMatchedJob[];
}

export type OverviewScope = 'experiment' | 'script' | CollectionScope;

/** A job of a collection (GET /collections/<organizer>/<value>/data) */
export interface CollectionJob {
    jr_job_id: string;
    label: string | null;
    state: string;
    settled: boolean;
    cluster: string | null;
    created: number | null;
    /** the arguments of its script (arguments.json) */
    args: Record<string, unknown>;
}

/** What a compare block shows of a field, per job */
export type CompareStat = 'last' | 'first' | 'min' | 'max' | 'mean' | 'count';

/** A column of a compare block: a statistic of a number field of an event */
export interface CompareMetric {
    event: string;
    field: string;
    stat?: CompareStat;
    title?: string;
    /** conditional formatting: a color scale over the column, its better end green */
    scale?: CompareScale;
    /** conditional formatting: the first rule a value matches colors its cell (before the scale) */
    rules?: CompareRule[];
}

export type CompareScale = 'higher' | 'lower';
export type CompareRuleOp = '<' | '<=' | '>' | '>=' | '==' | '!=';
export type CompareRuleColor = 'good' | 'bad' | 'warn' | 'info';

/** A conditional format of a compare column: `value <op> <value>` colors the cell */
export interface CompareRule {
    op: CompareRuleOp;
    value: number;
    color: CompareRuleColor;
}

/** GET /jobs/<jr>/overview/layout */
export interface JobOverviewLayout {
    layout: OverviewLayout;
    /** every layout the page can show, the one of the job first */
    layouts: { layout: OverviewLayout; source: JobOverviewLayout['source']; label: string | null }[];
    /** the name its layout file gives it */
    label: string | null;
    /** where it comes from: saved for the experiment / script, a layout file, a plugin, the setting, the built-in one */
    source: { kind: OverviewScope | 'file' | 'plugin' | 'setting' | 'default'; name: string | null };
    /** the charts of the built-in layout, to add to this one */
    blocks: OverviewBlock[];
    /** what a layout can be saved for; `collection`: the Overview of an experiment / group / project */
    keys: { experiment: string | null; script: string; collection?: { scope: CollectionScope; key: string } };
}

/** GET /overview/layouts */
export interface SavedOverviewLayout {
    scope: OverviewScope;
    key: string;
    layout: OverviewLayout;
    updated: number | null;
}

/** What an event of a JSONL file is for: plotted, shown in the log view, or neither */
export type JobDataRole = 'metric' | 'log' | 'other';

/** GET /jobs/<jr>/data: the data files of the artifact folders of a job and their schema */
export interface JobData {
    jr_job_id: string;
    folders: string[];
    /** the Overview of a collection: its jobs (their files are under "<job id>/") */
    jobs?: CollectionJob[];
    files: {
        path: string;
        size?: number;
        mtime?: number;
        rows?: number;
        /** the data processor that read the file ("jsonl", or one of a plugin: "csv", ...) */
        processor?: string;
        /** per event ("" for the records without an event envelope), its role, row count and fields */
        events?: { event: string; role: JobDataRole; count: number; truncated: boolean; fields: JobDataField[] }[];
        error?: string;
    }[];
    truncated: boolean;
}

/** GET /job/environment: what a job of a cluster finds in its environment */
export interface JobEnvironment {
    cluster: string;
    /** an example job id: the prefix is the job name, the suffix is drawn at submission */
    job_id: string;
    remote_folder: string;
    variables: {
        name: string;
        /** resolved for this cluster and name; null when it does not apply (no label, not a pipeline step) */
        value: string | null;
        /** when the value is known: at submission, when the job runs, or for pipeline steps only */
        known: 'submission' | 'run' | 'pipeline';
        description: string;
    }[];
    /** the job folder, one line each (a text tree) */
    tree: string[];
}

/** GET /sync: when the job index was last synced with the clusters (POST /sync adds `synced`) */
export interface SyncStatus {
    /** unix time of the last background sync, null before the first one */
    last: number | null;
    scanned: number | null;
    clusters: Record<string, number | null>;
    /** seconds between two background syncs, null when the server does not run them */
    interval: number | null;
    jobs: number;
    /** unix time of the soonest next round of the background sync (a cluster), null when none is planned */
    next?: number | null;
    /** the clusters being synced now */
    running?: string[];
    /** per cluster: true synced, false failed, 'recent': not asked, a full rsync ran less than min_refresh_interval ago */
    synced?: Record<string, boolean | 'recent'>;
    skipped?: string;
}

// ─── Janitor (/janitor routes) ─────────────────────────────────────

export type JanitorStatus = 'ok' | 'failed' | 'timeout' | 'skipped';

/** A background task running now. */
export interface JanitorTask {
    id: string;
    name: string;
    /** rsync | scp | ssh | periodic | cleanup | request | task */
    kind: string;
    cluster: string | null;
    started: number;
    pid: number | null;
    detail: Record<string, unknown>;
    /** The task this one runs in (the sync of an rsync), null for a task of its own. */
    parent?: string | null;
    parent_name?: string | null;
}

/** One finished task. */
export interface JanitorRun {
    id: string;
    name: string;
    kind: string;
    cluster: string | null;
    /** rsync / scp: pull (cluster -> here) or push */
    direction: 'pull' | 'push' | null;
    started: number;
    ended: number;
    duration: number;
    /** Seconds spent waiting for the cluster's sync queue. */
    waited: number | null;
    status: JanitorStatus;
    error: string | null;
    detail: Record<string, unknown>;
    /** Bytes received / sent (rsync --stats, scp, ssh output); a sync or book keeping adds up its rsyncs. */
    bytes_in: number | null;
    bytes_out: number | null;
    /** The task this one ran in (the sync of an rsync), null for a task of its own. */
    parent?: string | null;
    parent_name?: string | null;
}

/** One run of a periodic task, for the timeline of the Janitor page (GET /janitor/timeline). */
export interface JanitorTimelineRun {
    id: string;
    name: string;
    cluster: string | null;
    started: number;
    /** null: running now */
    ended: number | null;
    status: JanitorStatus | 'running';
    error: string | null;
    bytes_in: number | null;
    bytes_out: number | null;
    /** Seconds its steps (rsyncs) waited for the cluster's sync queue. */
    waited: number | null;
}

export interface JanitorTimeline {
    since: number;
    now: number;
    hours: number;
    runs: JanitorTimelineRun[];
}

export interface JanitorStat {
    name: string;
    kind: string;
    cluster: string | null;
    runs: number;
    failures: number;
    total: number;
    mean: number;
    p95: number | null;
    max: number;
    waited: number;
    last: number;
    last_status: JanitorStatus | null;
    bytes_in: number | null;
    bytes_out: number | null;
    /** The tasks its runs ran in (an rsync: its sync), most runs first; name null: the runs on their own. */
    parents?: { name: string | null; runs: number }[];
}

export interface JanitorQueueTicket {
    id: string;
    cluster: string;
    what: string | null;
    queued: number;
    pid: number | null;
    /** null: waiting its turn */
    started: number | null;
    expires: number;
}

/** A periodic task (state.db `periodic`): sync:<cluster>, book_keeping:<cluster>, reindex, ... */
export interface JanitorPeriodic {
    id: string;
    name: string;
    cluster: string | null;
    /** seconds between two runs, null: runs when asked (the scheduled-job checker) */
    interval: number | null;
    /** unix time of the next run (a request makes it sooner), null when none is planned */
    next_run: number | null;
    /** a run was asked for (Refresh, a slow rsync) and has not started yet */
    requested: number | null;
    running: boolean;
    last: JanitorRun | null;
}

export interface JanitorOverview {
    now: number;
    history_days: number;
    active: JanitorTask[];
    queue: JanitorQueueTicket[];
    periodic: JanitorPeriodic[];
    stats: { day: JanitorStat[]; week: JanitorStat[] };
    /** Calls to each cluster over the last day (rsync, scp, ssh). */
    clusters: Record<string, {
        calls: number;
        rsyncs: number;
        seconds: number;
        failures: number;
        waited: number;
        bytes_in: number;
        bytes_out: number;
    }>;
    archive_roots: string[];
}

export interface JanitorCleanupInfo {
    organizers: { name: string; values: { value: string; jobs: number }[] }[];
}

export interface JanitorSkipped {
    jr_job_id: string;
    value?: string;
    reason: string;
}

export interface JanitorArchiveItem {
    jr_job_id: string;
    value: string;
    cluster: string | null;
    from: string;
    to: string;
}

export interface JanitorArchiveResult {
    would_move?: JanitorArchiveItem[];
    moved?: JanitorArchiveItem[];
    skipped: JanitorSkipped[];
}

export interface JanitorStaleItem {
    jr_job_id: string;
    cluster: string | null;
    folder: string;
    modified: number | null;
    state: string | string[] | null;
}

export interface JanitorStaleResult {
    would_remove?: JanitorStaleItem[];
    removed?: JanitorStaleItem[];
    skipped: JanitorSkipped[];
}
