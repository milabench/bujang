import type { IconType } from 'react-icons';
import { LuBot, LuBrush, LuCalendarClock, LuFolderGit2, LuList, LuRocket, LuSend, LuSettings, LuWorkflow } from 'react-icons/lu';

/** Names of the bujang views. */
export type BujangView =
    | 'jobs'
    | 'submitJob'
    | 'jobDetails'
    | 'jobLogs'
    | 'pipelines'
    | 'pipelineDetails'
    | 'scheduled'
    | 'projects'
    | 'agent'
    | 'janitor'
    | 'setup'
    | 'settings';

/** URL builders the views use to link to each other. */
export interface BujangPaths {
    jobs: () => string;
    submitJob: () => string;
    jobDetails: (slurmJobId: string | number, jrJobId: string) => string;
    jobLogs: (slurmJobId: string | number, jrJobId: string) => string;
    pipelines: () => string;
    /** One saved pipeline: its graph and its runs, `runId` shows that run. */
    pipelineDetails: (name: string, runId?: string) => string;
    scheduled: () => string;
    /** Registered code repositories and the jobs linked into them. `name` links to one project's card. */
    projects: (name?: string) => string;
    /** Agent activity, optionally filtered on one session. */
    agent: (session?: string) => string;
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
    submitJob: '/jobs/submit',
    jobDetails: '/jobrunner/:slurmJobId/:jrJobId',
    jobLogs: '/joblogs/:slurmJobId/:jrJobId',
    pipelines: '/pipelines',
    pipelineDetails: '/pipelines/:pipelineName',
    scheduled: '/scheduled',
    projects: '/projects',
    agent: '/agent',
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
        submitJob: () => `${b}/jobs/submit`,
        jobDetails: (slurmJobId, jrJobId) => `${b}/jobrunner/${seg(slurmJobId)}/${seg(jrJobId)}`,
        jobLogs: (slurmJobId, jrJobId) => `${b}/joblogs/${seg(slurmJobId)}/${seg(jrJobId)}`,
        pipelines: () => `${b}/pipelines`,
        pipelineDetails: (name, runId) => `${b}/pipelines/${seg(name)}${runId ? `?run=${encodeURIComponent(runId)}` : ''}`,
        scheduled: () => `${b}/scheduled`,
        projects: (name) => `${b}/projects${name ? `#${encodeURIComponent(`project-${name}`)}` : ''}`,
        agent: (session) => (session ? `${b}/agent?session=${encodeURIComponent(session)}` : `${b}/agent`),
        janitor: (section) => `${b}/janitor${section ? `#${encodeURIComponent(section)}` : ''}`,
        settings: (section) => `${b}/settings${section ? `#${encodeURIComponent(section)}` : ''}`,
        setup: (step) => `${b}/setup${step ? `#${encodeURIComponent(step)}` : ''}`,
    };
}

export interface BujangNavItem {
    view: BujangView;
    label: string;
    path: string;
    /** Icon of the entry (a react-icons component); optional, hosts can ignore it. */
    icon?: IconType;
}

/** Sidebar entries for the top-level bujang views. */
export function bujangNavItems(paths: BujangPaths = createBujangPaths()): BujangNavItem[] {
    return [
        { view: 'setup', label: 'Setup Guide', path: paths.setup(), icon: LuRocket },
        { view: 'jobs', label: 'Jobs', path: paths.jobs(), icon: LuList },
        { view: 'submitJob', label: 'Submit Job', path: paths.submitJob(), icon: LuSend },
        { view: 'scheduled', label: 'Scheduled Jobs', path: paths.scheduled(), icon: LuCalendarClock },
        { view: 'pipelines', label: 'Pipelines', path: paths.pipelines(), icon: LuWorkflow },
        { view: 'projects', label: 'Projects', path: paths.projects(), icon: LuFolderGit2 },
        { view: 'agent', label: 'Agent Activity', path: paths.agent(), icon: LuBot },
        { view: 'janitor', label: 'Janitor', path: paths.janitor(), icon: LuBrush },
        { view: 'settings', label: 'Settings', path: paths.settings(), icon: LuSettings },
    ];
}
