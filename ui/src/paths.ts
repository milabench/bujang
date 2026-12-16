import type { IconType } from 'react-icons';
import { LuBot, LuBrush, LuCalendarClock, LuCpu, LuLayoutDashboard, LuList, LuRocket, LuSend, LuSettings, LuWorkflow } from 'react-icons/lu';

/** Names of the bujang views. */
export type BujangView =
    | 'jobs'
    | 'dashboards'
    | 'dashboardDetails'
    | 'submitJob'
    | 'jobDetails'
    | 'jobLogs'
    | 'pipelines'
    | 'pipelineDetails'
    | 'scheduled'
    | 'projects'
    | 'projectDetails'
    | 'experiments'
    | 'experimentDetails'
    | 'groups'
    | 'groupDetails'
    | 'agent'
    | 'clusters'
    | 'janitor'
    | 'setup'
    | 'settings';

/** URL builders the views use to link to each other. */
export interface BujangPaths {
    jobs: () => string;
    dashboards: () => string;
    dashboardDetails: (id: string) => string;
    submitJob: () => string;
    jobDetails: (slurmJobId: string | number, jrJobId: string) => string;
    jobLogs: (slurmJobId: string | number, jrJobId: string) => string;
    pipelines: () => string;
    /** One saved pipeline: its graph and its runs, `runId` shows that run. */
    pipelineDetails: (name: string, runId?: string) => string;
    scheduled: () => string;
    /** Registered code repositories and the jobs linked into them. `name` links to one project's card. */
    projects: (name?: string) => string;
    /** One project: its repository and its jobs. */
    projectDetails: (name: string) => string;
    /** Every experiment: a searchable, paginated table. */
    experiments: () => string;
    /** The jobs of one experiment. */
    experimentDetails: (value: string) => string;
    /** Every group: a searchable, paginated table. */
    groups: () => string;
    /** The jobs of one group. */
    groupDetails: (value: string) => string;
    /** Agent activity, optionally filtered on one session. */
    agent: (session?: string) => string;
    /** Clusters: the partitions, nodes, CPUs and GPUs of each cluster (sinfo). `name`: that cluster's card. */
    clusters: (name?: string) => string;
    /** Janitor: background tasks (running, periodic, history), sync queue, cleanups. `section`: a card id. */
    janitor: (section?: string) => string;
    /**
     * Settings: folders, database, SSH, secrets (read-only unless the server allows edits).
     * `section` links to one card: general, folders, database, ssh, secrets.
     */
    settings: (section?: string) => string;
    /** First-time setup wizard. `step`: welcome, folders, ssh, connect, first-job, secrets, mcp, next. */
    setup: (step?: string) => string;
}

/** Default URL layout (react-router patterns), relative to the host's basePath. */
export const defaultRoutePatterns: Record<BujangView, string> = {
    jobs: '/jobs',
    dashboards: '/dashboards',
    dashboardDetails: '/dashboards/:dashboardId',
    submitJob: '/jobs/submit',
    jobDetails: '/jobrunner/:slurmJobId/:jrJobId',
    jobLogs: '/joblogs/:slurmJobId/:jrJobId',
    pipelines: '/pipelines',
    pipelineDetails: '/pipelines/:pipelineName',
    scheduled: '/scheduled',
    projects: '/projects',
    projectDetails: '/projects/:projectName',
    experiments: '/experiments',
    experimentDetails: '/experiments/:value',
    groups: '/groups',
    groupDetails: '/groups/:value',
    agent: '/agent',
    clusters: '/clusters',
    janitor: '/janitor',
    setup: '/setup',
    settings: '/settings',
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
        dashboards: () => `${b}/dashboards`,
        dashboardDetails: (id) => `${b}/dashboards/${seg(id)}`,
        submitJob: () => `${b}/jobs/submit`,
        jobDetails: (slurmJobId, jrJobId) => `${b}/jobrunner/${seg(slurmJobId)}/${seg(jrJobId)}`,
        jobLogs: (slurmJobId, jrJobId) => `${b}/joblogs/${seg(slurmJobId)}/${seg(jrJobId)}`,
        pipelines: () => `${b}/pipelines`,
        pipelineDetails: (name, runId) => `${b}/pipelines/${seg(name)}${runId ? `?run=${encodeURIComponent(runId)}` : ''}`,
        scheduled: () => `${b}/scheduled`,
        projects: (section) => `${b}/projects${section ? `#${encodeURIComponent(section)}` : ''}`,
        projectDetails: (name) => `${b}/projects/${seg(name)}`,
        experiments: () => `${b}/experiments`,
        experimentDetails: (value) => `${b}/experiments/${seg(value)}`,
        groups: () => `${b}/groups`,
        groupDetails: (value) => `${b}/groups/${seg(value)}`,
        agent: (session) => (session ? `${b}/agent?session=${encodeURIComponent(session)}` : `${b}/agent`),
        clusters: (name) => `${b}/clusters${name ? `#${encodeURIComponent(name)}` : ''}`,
        janitor: (section) => `${b}/janitor${section ? `#${encodeURIComponent(section)}` : ''}`,
        settings: (section) => `${b}/settings${section ? `#${encodeURIComponent(section)}` : ''}`,
        setup: (step) => `${b}/setup${step ? `#${encodeURIComponent(step)}` : ''}`,
    };
}

export interface BujangNavItem {
    /** a bujang view, or the id of an extension page */
    view: BujangView | (string & {});
    label: string;
    path: string;
    /** Icon of the entry (a react-icons component); optional, hosts can ignore it. */
    icon?: IconType;
}

/**
 * Views a host opts into (bujangRoutes({ projects: true }), BujangProjectsNav): the Projects section links
 * the jobs into local code repositories, which only makes sense where the server runs on the user's machine.
 */
export const PROJECT_VIEWS: BujangView[] = ['projects', 'projectDetails'];

/** The experiments / groups pages (BujangOrganizerNav): opt-in too, bujangRoutes({ organizers: true }). */
export const ORGANIZER_VIEWS: BujangView[] = ['experiments', 'experimentDetails', 'groups', 'groupDetails'];

export const OPTIONAL_VIEWS: BujangView[] = [...PROJECT_VIEWS, ...ORGANIZER_VIEWS];

/** Sidebar entries for the top-level bujang views (the projects have their own section: BujangProjectsNav). */
export interface BujangNavOptions {
    /** the Setup Guide entry (default true): a host that sets bujang up itself leaves it out */
    setup?: boolean;
}

export function bujangNavItems(paths: BujangPaths = createBujangPaths(), options: BujangNavOptions = {}): BujangNavItem[] {
    const items: BujangNavItem[] = [
        { view: 'setup', label: 'Setup Guide', path: paths.setup(), icon: LuRocket },
        { view: 'jobs', label: 'Jobs', path: paths.jobs(), icon: LuList },
        { view: 'dashboards', label: 'Dashboards', path: paths.dashboards(), icon: LuLayoutDashboard },
        { view: 'submitJob', label: 'Submit Job', path: paths.submitJob(), icon: LuSend },
        { view: 'scheduled', label: 'Scheduled Jobs', path: paths.scheduled(), icon: LuCalendarClock },
        { view: 'pipelines', label: 'Pipelines', path: paths.pipelines(), icon: LuWorkflow },
        { view: 'agent', label: 'Agent Activity', path: paths.agent(), icon: LuBot },
        { view: 'clusters', label: 'Clusters', path: paths.clusters(), icon: LuCpu },
        { view: 'janitor', label: 'Janitor', path: paths.janitor(), icon: LuBrush },
        { view: 'settings', label: 'Settings', path: paths.settings(), icon: LuSettings },
    ];
    return items.filter((item) => item.view !== 'setup' || options.setup !== false);
}
