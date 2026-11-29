/** Names of the bujang views. */
export type BujangView =
    | 'jobs'
    | 'submitJob'
    | 'jobDetails'
    | 'jobLogs'
    | 'pipelines'
    | 'scheduled'
    | 'agent';

/** URL builders the views use to link to each other. */
export interface BujangPaths {
    jobs: () => string;
    submitJob: () => string;
    jobDetails: (slurmJobId: string | number, jrJobId: string) => string;
    jobLogs: (slurmJobId: string | number, jrJobId: string) => string;
    pipelines: () => string;
    scheduled: () => string;
    /** Agent activity, optionally filtered on one session. */
    agent: (session?: string) => string;
}

/** Default URL layout (react-router patterns), relative to the host's basePath. */
export const defaultRoutePatterns: Record<BujangView, string> = {
    jobs: '/jobs',
    submitJob: '/jobs/submit',
    jobDetails: '/jobrunner/:slurmJobId/:jrJobId',
    jobLogs: '/joblogs/:slurmJobId/:jrJobId',
    pipelines: '/pipelines',
    scheduled: '/scheduled',
    agent: '/agent',
};

/** Normalise "", "/", "/x/" to "", "", "/x". */
export function normalizeBasePath(basePath: string = ''): string {
    const trimmed = basePath.replace(/\/+$/, '');
    if (!trimmed) return '';
    return trimmed.startsWith('/') ? trimmed : `/${trimmed}`;
}

/** Path builders for the default layout mounted under `basePath`. */
export function createBujangPaths(basePath: string = ''): BujangPaths {
    const b = normalizeBasePath(basePath);
    const seg = (v: string | number) => encodeURIComponent(String(v));
    return {
        jobs: () => `${b}/jobs`,
        submitJob: () => `${b}/jobs/submit`,
        jobDetails: (slurmJobId, jrJobId) => `${b}/jobrunner/${seg(slurmJobId)}/${seg(jrJobId)}`,
        jobLogs: (slurmJobId, jrJobId) => `${b}/joblogs/${seg(slurmJobId)}/${seg(jrJobId)}`,
        pipelines: () => `${b}/pipelines`,
        scheduled: () => `${b}/scheduled`,
        agent: (session) => (session ? `${b}/agent?session=${encodeURIComponent(session)}` : `${b}/agent`),
    };
}

export interface BujangNavItem {
    view: BujangView;
    label: string;
    path: string;
}

/** Sidebar entries for the top-level bujang views. */
export function bujangNavItems(paths: BujangPaths = createBujangPaths()): BujangNavItem[] {
    return [
        { view: 'jobs', label: 'Jobs', path: paths.jobs() },
        { view: 'submitJob', label: 'Submit Job', path: paths.submitJob() },
        { view: 'scheduled', label: 'Scheduled Jobs', path: paths.scheduled() },
        { view: 'pipelines', label: 'Pipelines', path: paths.pipelines() },
        { view: 'agent', label: 'Agent Activity', path: paths.agent() },
    ];
}
