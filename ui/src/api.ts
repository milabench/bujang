// HTTP client for the bujang /api/slurm/* routes.
//
// Every request goes through the axios instance and apiBase configured with
// `configureBujangApi` (BujangProvider calls it for you). Paths below are
// relative to apiBase (default "/api/slurm").
import axios from 'axios';
import type { AxiosError, AxiosRequestConfig } from 'axios';
import type {
    ApiError,
    CollectionNotes,
    CollectionScope,
    SlurmJob,
    SlurmJobSubmitResponse,
    SlurmJobLogResponse,
    SlurmJobAccounting,
    SlurmJobDetail,
    SlurmClusterInfo,
    ClusterSinfo,
    SlurmProfile,
    SlurmClusterStatus,
    PersitedJobInfo,
    SlurmJobStatusResponse,
    JobRefreshResponse,
    JobDeleteResponse,
    EarlySyncResponse,
    PipelineTemplatePayload,
    PipelineRunResponse,
    PipelineRunSummary,
    PipelineRunStatus,
    ScheduledJob,
    ScheduledJobRun,
    ScheduledJobTemplateDiff,
    AgentEvent,
    AgentSession,
    SettingsInfo,
    SettingsUpdateResponse,
    UpdateCheck,
    OrganizerGroups,
    OrganizerValuesPage,
    Project,
    ProjectsInfo,
    ProjectsSyncReport,
    SyncStatus,
    JobEnvironment,
    JobArtifacts,
    JobData,
    JobDataRole,
    JobOverviewLayout,
    CustomDashboard,
    OverviewLayout,
    OverviewScope,
    SavedOverviewLayout,
    JobMarks,
    UpdateResult,
    SettingsSecrets,
    SshSettings,
    SshPlan,
    SshPlanRequest,
    SshTestResponse,
    SshConnections,
    SshLogin,
    JobAttachment,
    JanitorOverview,
    JanitorRun,
    JanitorTimeline,
    JanitorCleanupInfo,
    JanitorArchiveResult,
    JanitorStaleResult,
} from './types';

export const DEFAULT_API_BASE = '/api/slurm';

/**
 * What bujang needs from an axios instance. Typed structurally so the host's instance fits even
 * when its axios version differs from the one bujang was built with.
 */
export interface BujangHttpClient {
    get<T = any>(url: string, config?: any): Promise<{ data: T }>;
    post<T = any>(url: string, data?: any, config?: any): Promise<{ data: T }>;
    put<T = any>(url: string, data?: any, config?: any): Promise<{ data: T }>;
    delete<T = any>(url: string, config?: any): Promise<{ data: T }>;
}

export interface BujangApiConfig {
    /** Prefix of the bujang routes. Joined to the axios instance's baseURL (axios semantics). */
    apiBase?: string;
    /** Axios instance to send requests with (interceptors, auth headers, baseURL...). */
    axios?: BujangHttpClient;
}

const defaultInstance: BujangHttpClient = axios.create({ timeout: 10000 });

let currentInstance: BujangHttpClient = defaultInstance;
let currentBase: string = DEFAULT_API_BASE;

const trimSlash = (s: string) => s.replace(/\/+$/, '');

/** Configure the instance and prefix used by every API function. */
export function configureBujangApi(config: BujangApiConfig = {}): void {
    currentInstance = config.axios ?? defaultInstance;
    currentBase = trimSlash(config.apiBase ?? DEFAULT_API_BASE);
}

/** Current API configuration (read-only snapshot). */
export function getBujangApiConfig(): { apiBase: string; axios: BujangHttpClient } {
    return { apiBase: currentBase, axios: currentInstance };
}

/** The prefix of a URL the browser opens itself (a link, an image): apiBase after the baseURL of the axios instance, as axios joins them. */
const urlBase = (): string => {
    const baseURL = (currentInstance as { defaults?: { baseURL?: string } }).defaults?.baseURL;
    return baseURL && !/^([a-z][a-z\d+.-]*:)?\/\//i.test(currentBase) ? `${trimSlash(baseURL)}/${currentBase.replace(/^\/+/, '')}` : currentBase;
};

const api = {
    get: <T = any>(path: string, config?: AxiosRequestConfig) => currentInstance.get<T>(currentBase + path, config),
    post: <T = any>(path: string, data?: unknown, config?: AxiosRequestConfig) => currentInstance.post<T>(currentBase + path, data, config),
    put: <T = any>(path: string, data?: unknown, config?: AxiosRequestConfig) => currentInstance.put<T>(currentBase + path, data, config),
    delete: <T = any>(path: string, config?: AxiosRequestConfig) => currentInstance.delete<T>(currentBase + path, config),
};

const handleError = (error: unknown): never => {
    // Rethrow cancellations as-is so React Query can tell aborts apart from failures.
    if (axios.isCancel(error)) {
        throw error;
    }
    if (axios.isAxiosError(error)) {
        const axiosError = error as AxiosError;
        const data = axiosError.response?.data as { error?: string; message?: string } | undefined;
        throw {
            message: data?.error || data?.message || axiosError.message,
            status: axiosError.response?.status || 500,
        } as ApiError;
    }
    throw {
        message: 'An unexpected error occurred',
        status: 500,
    } as ApiError;
};


// Slurm-related API functions
export const getSlurmJobs = async (): Promise<SlurmJob[]> => {
    try {
        const response = await api.get('/jobs');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmPersistedJobs = async (): Promise<PersitedJobInfo[]> => {
    try {
        const response = await api.get('/jobs/persited');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmClusterStatus = async (): Promise<SlurmClusterStatus> => {
    try {
        const response = await api.get('/status');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};


export const cancelSlurmJob = async (jobId: string): Promise<{ success: boolean; message?: string; error?: string }> => {
    try {
        const response = await api.post(`/cancel/${jobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

/** scontrol release of a held job (a pipeline step submitted with --hold) */
export const releaseSlurmJob = async (jobId: string): Promise<{ success: boolean; message?: string; error?: string }> => {
    try {
        const response = await api.post(`/release/${jobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

/** scontrol update Priority= / Nice= of a pending job */
export const setSlurmJobPriority = async (
    jobId: string,
    change: { priority?: number; nice?: number },
): Promise<{ success: boolean; message?: string; error?: string }> => {
    try {
        const response = await api.post(`/priority/${jobId}`, change);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobInfo = async (jrJobId: string, jobId?: string): Promise<SlurmJobDetail> => {
    try {
        const url = jobId
            ? `/jobs/${jrJobId}/info/${jobId}`
            : `/jobs/${jrJobId}/info`;
        const response = await api.get(url);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStdout = async (jrJobId: string): Promise<string> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/stdout/tail`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStderr = async (jrJobId: string): Promise<string> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/stderr/tail`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStdoutSize = async (jrJobId: string): Promise<number> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/stdout/size`);
        const size = typeof response.data === 'object' && response.data.size !== undefined
            ? response.data.size
            : typeof response.data === 'number'
                ? response.data
                : parseInt(response.data, 10);
        if (isNaN(size)) {
            throw new Error('Invalid size response from server');
        }
        return size;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStderrSize = async (jrJobId: string): Promise<number> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/stderr/size`);
        const size = typeof response.data === 'object' && response.data.size !== undefined
            ? response.data.size
            : typeof response.data === 'number'
                ? response.data
                : parseInt(response.data, 10);
        if (isNaN(size)) {
            throw new Error('Invalid size response from server');
        }
        return size;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStdoutFull = async (jrJobId: string, start?: number, end?: number): Promise<string> => {
    try {
        let url = `/jobs/${jrJobId}/stdout`;
        if (start !== undefined && end !== undefined) {
            url += `/${start}/${end}`;
        }
        const response = await api.get<SlurmJobLogResponse>(url);

        // Handle new JSON response format
        if (typeof response.data === 'object' && 'data' in response.data) {
            return response.data.data;
        }

        // Fallback for old string response format
        return response.data as unknown as string;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStderrFull = async (jrJobId: string, start?: number, end?: number): Promise<string> => {
    try {
        let url = `/jobs/${jrJobId}/stderr`;
        if (start !== undefined && end !== undefined) {
            url += `/${start}/${end}`;
        }
        const response = await api.get<SlurmJobLogResponse>(url);

        // Handle new JSON response format
        if (typeof response.data === 'object' && 'data' in response.data) {
            return response.data.data;
        }

        // Fallback for old string response format
        return response.data as unknown as string;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStatus = async (jobId: string): Promise<SlurmJob> => {
    try {
        const response = await api.get(`/jobs/${jobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobAccounting = async (jrJobId: string, jobId: string): Promise<SlurmJobAccounting> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/acc/${jobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmClusterInfo = async (): Promise<SlurmClusterInfo> => {
    try {
        const response = await api.get('/cluster');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};



export const getSlurmTemplates = async (): Promise<string[]> => {
    try {
        const response = await api.get('/templates');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmTemplateContent = async (templateName: string): Promise<string> => {
    try {
        const response = await api.get(`/templates/${templateName}`);
        return response.data.content;
    } catch (error) {
        return handleError(error);
    }
};

export const saveSlurmTemplate = async (request: {
    name: string;
    content: string;
}): Promise<{ success: boolean; message?: string; error?: string }> => {
    try {
        const response = await api.post('/save-template', request);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmProfiles = async (): Promise<SlurmProfile[]> => {
    try {
        const response = await api.get('/profiles');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export interface SlurmCluster {
    name: string;
    ssh: string;
    login?: string;
    proxy?: boolean;
}

/** The variables bujang sets in a job of `cluster`, resolved for a job named `name` (label or job name). */
export const getJobEnvironment = async (cluster: string, name?: string): Promise<JobEnvironment> => {
    try {
        const response = await api.get('/job/environment', { params: { cluster, name: name || undefined } });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** What `sinfo --json` said of a cluster last (asked again in the background once a day old). */
export const getClusterSinfo = async (name: string): Promise<ClusterSinfo> => {
    try {
        const response = await api.get(`/clusters/${encodeURIComponent(name)}/sinfo`);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Ask the cluster `sinfo --json` now. */
export const refreshClusterSinfo = async (name: string): Promise<ClusterSinfo> => {
    try {
        const response = await api.post(`/clusters/${encodeURIComponent(name)}/sinfo/refresh`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getSlurmClusters = async (): Promise<SlurmCluster[]> => {
    try {
        const response = await api.get('/clusters');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};



export const saveSlurmProfile = async (request: {
    name: string;
    description?: string;
    cluster?: string;
    sbatch_args: string[];
}): Promise<{ success: boolean; message?: string; error?: string }> => {
    try {
        const response = await api.post('/save-profile', request);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const submitSlurmJob = async (request: {
    script: string;
    job_name?: string;
    /** label template ("train lr={LR}"), else the script's BUJANG_JOB_LABEL */
    label?: string;
    cluster?: string;
    sbatch_args?: string[];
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
    dependency?: [string, string][];
    /** Files for the job: <job folder>/input/<name> on the cluster before it starts ($BUJANG_INPUT_DIR). */
    files?: JobAttachment[];
    /** A registered project: the job folder is linked into its repository (see getProjects). */
    project?: string;
}): Promise<SlurmJobSubmitResponse> => {
    try {
        const response = await api.post('/submit', request);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobCluster = async (jrJobId: string): Promise<{
    cluster: string;
    login?: string;
    executor?: string;
    /** the Slurm id of the job, once known (null for an ssh step) */
    slurm_id?: string | null;
}> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/cluster`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobScript = async (jrJobId: string): Promise<{
    /** as written: `# {START}` / `# {END}`, without the blocks bujang inserted at submission */
    script: string;
    /** script.sbatch as submitted */
    raw_script?: string;
    sbatch_args: string[];
    job_name: string;
    error?: string;
}> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/script`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const rerunSlurmJob = async (jrJobId: string): Promise<SlurmJobSubmitResponse> => {
    try {
        const response = await api.get(`/rerun/${jrJobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

/** Whether a job is important, its groups, every group known, and whether it can be committed. */
export const getJobMarks = async (jrJobId: string): Promise<JobMarks> => {
    try {
        const response = await api.get(`/jobs/${encodeURIComponent(jrJobId)}/marks`);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Mark a job important, set its groups (existing or new names); a field left out is kept. */
export const setJobMarks = async (jrJobId: string, marks: { important?: boolean; groups?: string[] }): Promise<JobMarks> => {
    try {
        const response = await api.post(`/jobs/${encodeURIComponent(jrJobId)}/marks`, marks);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Commit the job folder to the git repository of the local cache (only when there is one). */
export const saveSlurmJob = async (jrJobId: string, message: string): Promise<{ success?: boolean; error?: string }> => {
    try {
        const response = await api.get(`/job/save/${jrJobId}/${encodeURIComponent(message)}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

// Secrets-related API functions
export const testSlurmSecret = async (name: string): Promise<{ name: string; masked: string } | null> => {
    try {
        const response = await api.get(`/secrets/test/${name}`);
        return response.data;
    } catch {
        return null;
    }
};

export const listSlurmSecrets = async (): Promise<string[]> => {
    try {
        const response = await api.get('/secrets/list');
        return response.data;
    } catch {
        return [];
    }
};


/** Add or replace a secret of the .secrets file. The value is sent once and never returned. */
export const setSlurmSecret = async (key: string, value: string): Promise<{ success: boolean; message?: string }> => {
    try {
        const response = await api.post('/secrets/set', { key, value });
        return response.data;
    } catch (error) { return handleError(error); }
};

export const deleteSlurmSecret = async (name: string): Promise<{ success: boolean; message?: string }> => {
    try {
        const response = await api.delete(`/secrets/delete/${encodeURIComponent(name)}`);
        return response.data;
    } catch (error) { return handleError(error); }
};


// Settings (writes answer 403 when the server is read-only)
export const getSettings = async (): Promise<SettingsInfo> => {
    try {
        const response = await api.get('/settings');
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Write local_cache / workdir / database_url / show_examples (null: remove it) to the user file. */
export const updateSettings = async (
    values: Partial<
        Record<'local_cache' | 'workdir' | 'database_url' | 'mcp_instructions', string | null> & {
            show_examples: boolean;
            jobs_merged: boolean;
            overview_layout: OverviewLayout | null;
        }
    >,
): Promise<SettingsUpdateResponse> => {
    try {
        const response = await api.put('/settings', values);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The files of results/ and output/ of a job folder (reports first). */
export const getJobArtifacts = async (jrJobId: string): Promise<JobArtifacts> => {
    try {
        const response = await api.get(`/jobs/${encodeURIComponent(jrJobId)}/artifacts`, { timeout: 30000 });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** URL of an artifact, to open in a tab: its relative links (images, scripts) resolve next to it. */
export const jobArtifactUrl = (jrJobId: string, path: string): string =>
    `${urlBase()}/jobs/${encodeURIComponent(jrJobId)}/artifacts/${path.split('/').map(encodeURIComponent).join('/')}`;

/** The layout of a job's Overview tab and where it comes from. */
export const getJobOverviewLayout = async (jrJobId: string): Promise<JobOverviewLayout> => {
    try {
        const response = await api.get(`${dataBase(jrJobId)}/overview/layout`, { timeout: 60000 });
        return response.data;
    } catch (error) { return handleError(error); }
};

/**
 * The id the Overview of a collection goes by: "@<organizer>/<value>" ("@experiments/lr-sweep"). The data and
 * layout calls below take it in place of a job id: the panels of a job's Overview work on the jobs of the
 * collection (each file under "<job id>/", each row with `_job`, `_label`, `args`).
 */
export const collectionId = (organizer: string, value: string): string => `@${organizer}/${value}`;

/** /jobs/<id>, or /collections/<organizer>/<value> for a collection id */
const dataBase = (id: string): string => {
    if (id.startsWith('@')) {
        const [organizer, ...rest] = id.slice(1).split('/');
        return `/collections/${encodeURIComponent(organizer)}/${encodeURIComponent(rest.join('/'))}`;
    }
    return `/jobs/${encodeURIComponent(id)}`;
};

/** The Overview layouts saved for an experiment or a script. */
export const getOverviewLayouts = async (): Promise<SavedOverviewLayout[]> => {
    try {
        const response = await api.get('/overview/layouts');
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Save the Overview layout of an experiment or a script; null removes it. */
export const saveOverviewLayout = async (
    scope: OverviewScope, key: string, layout: OverviewLayout | null,
): Promise<{ success: boolean; scope: OverviewScope; key: string; removed: boolean }> => {
    try {
        const response = await api.post('/overview/layouts', { scope, key, layout });
        return response.data;
    } catch (error) { return handleError(error); }
};

/**
 * The Markdown note of a collection: what its investigation is for, shown above its Overview
 * panels. `markdown` is null when none has been written. A project's note lives in the project's
 * own repository, versioned with the code it describes; every other scope's is in the local cache.
 */
export const getCollectionNotes = async (
    organizer: CollectionScope, value: string,
): Promise<CollectionNotes> => {
    try {
        const response = await api.get(
            `/collections/${encodeURIComponent(organizer)}/${encodeURIComponent(value)}/notes`,
        );
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Save a collection's Markdown note in full; null or blank removes it. */
export const saveCollectionNotes = async (
    organizer: CollectionScope, value: string, markdown: string | null,
): Promise<{ success: boolean; path: string; removed: boolean }> => {
    try {
        const response = await api.post(
            `/collections/${encodeURIComponent(organizer)}/${encodeURIComponent(value)}/notes`,
            { markdown },
        );
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Custom dashboards: glob patterns and/or manual run lists compared via /collections/dashboards/<id>/* */
export const getDashboards = async (): Promise<{ dashboards: CustomDashboard[] }> => {
    try {
        const response = await api.get('/dashboards');
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getDashboard = async (dashboardId: string): Promise<CustomDashboard> => {
    try {
        const response = await api.get(`/dashboards/${encodeURIComponent(dashboardId)}`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const saveDashboard = async (payload: {
    id?: string;
    name: string;
    description?: string;
    glob?: string;
    jobs?: string[];
}): Promise<CustomDashboard> => {
    try {
        const response = await api.post('/dashboards', payload);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const deleteDashboard = async (dashboardId: string): Promise<{ deleted: string }> => {
    try {
        const response = await api.delete(`/dashboards/${encodeURIComponent(dashboardId)}`);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The data files of the artifact folders of a job, with their events and fields (cached server side). */
export const getJobData = async (jrJobId: string): Promise<JobData> => {
    try {
        const response = await api.get(`${dataBase(jrJobId)}/data`, { timeout: 60000 });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Query of GET /jobs/<jr>/data/rows: comma separated files (or globs), events, dotted fields. */
export interface JobDataRowsQuery {
    files?: string[];
    events?: string[];
    /** only the rows of these roles ('log': the log view) */
    roles?: JobDataRole[];
    fields?: string[];
    /** only the rows having these fields */
    require?: string[];
    limit?: number;
    /** which rows when there are more than `limit`: the last ones ('latest') or the first ones; the server's
     *  data_rows_latest setting when absent */
    order?: 'latest' | 'first';
}

const rowsParams = (query: JobDataRowsQuery): URLSearchParams => {
    const params = new URLSearchParams();
    if (query.files?.length) params.set('files', query.files.join(','));
    if (query.events?.length) params.set('event', query.events.join(','));
    if (query.roles?.length) params.set('role', query.roles.join(','));
    if (query.fields?.length) params.set('fields', query.fields.join(','));
    if (query.require?.length) params.set('require', query.require.join(','));
    if (query.limit) params.set('limit', String(query.limit));
    if (query.order) params.set('order', query.order);
    return params;
};

/** The answers of a collection's rows the server sent from its cache while it rebuilds them (header
 *  X-Bujang-Cache: stale): their queries ask again after STALE_ROWS_RETRY (`rowsRefetchInterval`). */
const staleRows = new WeakSet<object>();
const STALE_ROWS_RETRY = 3000;

/** The rows of the data files of a job (each with `_file` and `_name`), for plots. */
export const getJobDataRows = async (jrJobId: string, query: JobDataRowsQuery): Promise<Record<string, unknown>[]> => {
    try {
        const response = await api.get(`${dataBase(jrJobId)}/data/rows?${rowsParams(query)}`, { timeout: 120000 });
        // a host's client may not give the headers (BujangHttpClient): then no retry, the next sync refreshes
        const headers = (response as { headers?: Record<string, unknown> }).headers;
        if (headers?.['x-bujang-cache'] === 'stale' && response.data && typeof response.data === 'object') {
            staleRows.add(response.data);
        }
        return response.data;
    } catch (error) { return handleError(error); }
};

/** `refetchInterval` of a rows query: again soon while the server rebuilds the cached rows it sent. */
export const rowsRefetchInterval = (query: { state: { data?: unknown } }): number | false =>
    query.state.data && typeof query.state.data === 'object' && staleRows.has(query.state.data)
        ? STALE_ROWS_RETRY
        : false;

/** URL of the rows of a job: a Vega-Lite / Altair data url (relative to the page when apiBase is). */
export const jobDataRowsUrl = (jrJobId: string, query: JobDataRowsQuery): string =>
    `${urlBase()}${dataBase(jrJobId)}/data/rows?${rowsParams(query)}`;

/** When the job index was last synced with the clusters. */
export const getSyncStatus = async (): Promise<SyncStatus> => {
    try {
        const response = await api.get('/sync');
        return response.data;
    } catch (error) { return handleError(error); }
};

/** rsync the clusters with active jobs now and index what changed (can take a few seconds). */
export const syncNow = async (): Promise<SyncStatus> => {
    try {
        const response = await api.post('/sync', {}, { timeout: 120_000 });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The organizer folders (clusters/, experiments/, ...): their values and the job ids under each. */
export const getOrganizers = async (): Promise<OrganizerGroups[]> => {
    try {
        const response = await api.get('/organizers');
        return response.data;
    } catch (error) { return handleError(error); }
};

/** A page of the values of an organizer (experiments, groups): job count, last activity; `search` in the name. */
export const getOrganizerValues = async (
    name: string,
    params: { search?: string; sort?: 'last' | 'name' | 'jobs'; offset?: number; limit?: number } = {},
): Promise<OrganizerValuesPage> => {
    try {
        const response = await api.get(`/organizers/${encodeURIComponent(name)}/values`, {
            params: { ...params, search: params.search || undefined },
        });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The registered projects: code repositories the jobs tagged for them are linked into. */
export const getProjects = async (): Promise<ProjectsInfo> => {
    try {
        const response = await api.get('/projects');
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Register a repository (or change its folder): makes <path>/<folder> and links the jobs already tagged. */
export const registerProject = async (
    body: { name: string; path: string; folder?: string },
): Promise<{ project: Project; sync?: ProjectsSyncReport[string] }> => {
    try {
        const response = await api.post('/projects', body);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Forget a project: its links leave the repository, the other files of the folder stay. */
export const removeProject = async (name: string): Promise<{ name: string; removed: string[] }> => {
    try {
        const response = await api.delete(`/projects/${encodeURIComponent(name)}`);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Relink the jobs into the repositories now (one project, or all). */
export const syncProjects = async (name?: string): Promise<ProjectsSyncReport> => {
    try {
        const response = await api.post('/projects/sync', name ? { name } : {});
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The running version against PyPI; the server asks PyPI once a day, `force` asks now. */
export const getUpdateCheck = async (force = false): Promise<UpdateCheck> => {
    try {
        const response = await api.get('/update', { params: { force: force ? 1 : undefined } });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Upgrade bujang on the server, which then restarts (403 when read-only, 409 for a source checkout). */
export const installUpdate = async (): Promise<UpdateResult> => {
    try {
        const response = await api.post('/update', {}, { timeout: 660_000 });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Secret names, their source and env shadowing (never the values). */
export const getSettingsSecrets = async (): Promise<SettingsSecrets> => {
    try {
        const response = await api.get('/settings/secrets');
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getSshSettings = async (file?: string): Promise<SshSettings> => {
    try {
        const response = await api.get('/settings/ssh', { params: { file: file || undefined } });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The diff of an install (default) or remove, nothing written. */
export const planSshConfig = async (request: SshPlanRequest & { action?: 'install' | 'remove' }): Promise<SshPlan> => {
    try {
        const response = await api.post('/settings/ssh/plan', request);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const installSshConfig = async (request: SshPlanRequest): Promise<SshPlan> => {
    try {
        const response = await api.post('/settings/ssh/install', request);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const removeSshConfig = async (request: SshPlanRequest): Promise<SshPlan> => {
    try {
        const response = await api.post('/settings/ssh/remove', request);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** `bujang ssh test`: read only, never prompts; can take up to ~3 x (timeout + 5) s. */
export const testSshConnections = async (
    request: { clusters?: string[]; timeout?: number; file?: string } = {},
): Promise<SshTestResponse> => {
    const timeout = request.timeout ?? 10;
    try {
        const response = await api.post('/settings/ssh/test', request, { timeout: (3 * (timeout + 5) + 10) * 1000 });
        return response.data;
    } catch (error) { return handleError(error); }
};


/** The ssh hosts of the clusters and whether their shared connection is open (local check, fast). */
export const getSshConnections = async (cluster?: string): Promise<SshConnections> => {
    try {
        const response = await api.get('/ssh/connections', { params: { cluster: cluster || undefined } });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** Open the shared connection of a host (or of the login node of `cluster`); poll getSshLogin for the prompts. */
export const startSshLogin = async (request: { host?: string; cluster?: string }): Promise<SshLogin> => {
    try {
        const response = await api.post('/ssh/login', request);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getSshLogin = async (id: string): Promise<SshLogin> => {
    try {
        const response = await api.get(`/ssh/login/${encodeURIComponent(id)}`);
        return response.data;
    } catch (error) { return handleError(error); }
};

/** The answer of the waiting prompt (MFA passcode, ...): handed to ssh, never stored. */
export const answerSshLogin = async (id: string, answer: string): Promise<SshLogin> => {
    try {
        const response = await api.post(`/ssh/login/${encodeURIComponent(id)}/answer`, { answer });
        return response.data;
    } catch (error) { return handleError(error); }
};

export const cancelSshLogin = async (id: string): Promise<SshLogin> => {
    try {
        const response = await api.post(`/ssh/login/${encodeURIComponent(id)}/cancel`, {});
        return response.data;
    } catch (error) { return handleError(error); }
};

// Pipeline template file management (matching server endpoints)
export const getPipelineTemplatesList = async (): Promise<string[]> => {
    try {
        const response = await api.get('/pipeline/template/list');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const savePipelineToFile = async (pipelineData: PipelineTemplatePayload): Promise<{ success?: boolean; error?: string }> => {
    try {
        const response = await api.post('/pipeline/template/save', pipelineData);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const runPipelineTemplate = async (
    name: string,
    options: { experiment?: string; project?: string } = {},
): Promise<PipelineRunResponse> => {
    try {
        // Returns right away, the jobs are submitted in the background (see getPipelineRunStatus)
        const response = await api.post(`/pipeline/run/${encodeURIComponent(name)}`, { context: {}, ...options });
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getPipelineRuns = async (): Promise<PipelineRunSummary[]> => {
    try {
        const response = await api.get('/pipeline/runs');
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getPipelineRunStatus = async (runId: string): Promise<PipelineRunStatus> => {
    try {
        // one ssh call per cluster of the run
        const response = await api.get(`/pipeline/runs/${encodeURIComponent(runId)}`, { timeout: 60000 });
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const loadPipelineFromFile = async (name: string): Promise<Record<string, unknown>> => {
    try {
        const response = await api.get(`/pipeline/template/load/${name}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

/** Status of a pipeline step that runs over ssh (data mover): it has no slurm job id */
export const getSshJobStatus = async (jrJobId: string): Promise<SlurmJobStatusResponse> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/ssh/status`, { timeout: 30000 });
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const getSlurmJobStatusSimple = async (jrJobId: string, jobId: string): Promise<SlurmJobStatusResponse> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/status/${jobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

/** rsync the job folder from the login node and ask its cluster for its state now (the Refresh button) */
export const refreshJob = async (jrJobId: string): Promise<JobRefreshResponse> => {
    try {
        const response = await api.post(`/jobs/${encodeURIComponent(jrJobId)}/refresh`, {}, { timeout: 120_000 });
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

/** Delete the folder of a job that has no Slurm job, locally and on its cluster (refused otherwise) */
export const deleteJobFolder = async (jrJobId: string): Promise<JobDeleteResponse> => {
    try {
        const response = await api.delete(`/jobs/${encodeURIComponent(jrJobId)}`, { timeout: 60_000 });
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};

export const earlySyncJob = async (jrJobId: string, jobId: string): Promise<EarlySyncResponse> => {
    try {
        const response = await api.get(`/jobs/${jrJobId}/earlysync/${jobId}`);
        return response.data;
    } catch (error) {
        return handleError(error);
    }
};


// ── Scheduled Slurm Jobs ────────────────────────────────────────────

export const getScheduledJobs = async (): Promise<ScheduledJob[]> => {
    try {
        const response = await api.get('/scheduled/list');
        return response.data;
    } catch (error) { return handleError(error); }
};

export const createScheduledJob = async (data: Partial<ScheduledJob>): Promise<ScheduledJob> => {
    try {
        const response = await api.post('/scheduled/create', data);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const updateScheduledJob = async (id: number, data: Partial<ScheduledJob>): Promise<ScheduledJob> => {
    try {
        const response = await api.put(`/scheduled/${id}`, data);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const deleteScheduledJob = async (id: number): Promise<{ status: string }> => {
    try {
        const response = await api.delete(`/scheduled/${id}`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const toggleScheduledJob = async (id: number): Promise<ScheduledJob> => {
    try {
        const response = await api.post(`/scheduled/${id}/toggle`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const runScheduledJobNow = async (id: number): Promise<ScheduledJobRun> => {
    try {
        const response = await api.post(`/scheduled/${id}/run-now`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getScheduledJobRuns = async (id: number): Promise<ScheduledJobRun[]> => {
    try {
        const response = await api.get(`/scheduled/${id}/runs`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getScheduledJobTemplateDiff = async (id: number): Promise<ScheduledJobTemplateDiff> => {
    try {
        const response = await api.get(`/scheduled/${id}/template-diff`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const syncScheduledJobTemplate = async (id: number): Promise<ScheduledJob> => {
    try {
        const response = await api.post(`/scheduled/${id}/sync-template`);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getAgentSessions = async (): Promise<AgentSession[]> => {
    try {
        const response = await api.get('/agent/sessions');
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getAgentActivity = async (
    params: { session?: string; writes?: boolean; limit?: number } = {},
): Promise<AgentEvent[]> => {
    try {
        const response = await api.get('/agent/activity', {
            params: {
                session: params.session || undefined,
                writes: params.writes ? 1 : undefined,
                limit: params.limit ?? 500,
            },
        });
        return response.data;
    } catch (error) { return handleError(error); }
};

/** A browser File as a submission attachment (base64). */
export const fileToAttachment = (file: File, name: string = file.name): Promise<JobAttachment> =>
    new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(reader.error);
        reader.onload = () => {
            const url = String(reader.result);
            resolve({ name, content: url.slice(url.indexOf(',') + 1) });
        };
        reader.readAsDataURL(file);
    });

// ─── Janitor ───────────────────────────────────────────────────────

export const getJanitor = async (): Promise<JanitorOverview> => {
    try {
        const response = await api.get('/janitor');
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getJanitorHistory = async (
    params: { name?: string; kind?: string; cluster?: string; status?: string; since?: number; limit?: number } = {},
): Promise<{ runs: JanitorRun[] }> => {
    try {
        const response = await api.get('/janitor/history', { params });
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getJanitorTimeline = async (hours = 24): Promise<JanitorTimeline> => {
    try {
        const response = await api.get('/janitor/timeline', { params: { hours } });
        return response.data;
    } catch (error) { return handleError(error); }
};

export const getJanitorCleanup = async (): Promise<JanitorCleanupInfo> => {
    try {
        const response = await api.get('/janitor/cleanup');
        return response.data;
    } catch (error) { return handleError(error); }
};

export const janitorArchive = async (
    body: { organizer: string; value?: string | null; dry_run: boolean },
): Promise<JanitorArchiveResult> => {
    try {
        const response = await api.post('/janitor/archive', body);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const janitorRemoveStale = async (
    body: { older_than_days: number; dry_run: boolean },
): Promise<JanitorStaleResult> => {
    try {
        const response = await api.post('/janitor/remove-stale', body);
        return response.data;
    } catch (error) { return handleError(error); }
};

export const janitorPrune = async (): Promise<{ removed: number }> => {
    try {
        const response = await api.post('/janitor/prune');
        return response.data;
    } catch (error) { return handleError(error); }
};

/** A UI extension a plugin of the server ships (Plugin.ui_extension) */
export interface UiExtensionInfo {
    name: string;
    version?: string | null;
    /** relative to the API prefix */
    url: string;
    /** the Overview block kinds the plugin declares */
    block_kinds?: string[];
}

export const getUiExtensions = async (): Promise<UiExtensionInfo[]> => {
    try {
        const response = await api.get<{ extensions: UiExtensionInfo[] }>('/ui/extensions');
        return response.data.extensions ?? [];
    } catch (error) {
        return handleError(error);
    }
};

/** The URL the browser imports a UI extension from (apiBase after the baseURL of the axios instance) */
export const uiExtensionUrl = (url: string): string => `${urlBase()}${url}`;
