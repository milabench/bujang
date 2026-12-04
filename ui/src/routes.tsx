import React from 'react';
import { Route } from 'react-router-dom';
import { defaultRoutePatterns, normalizeBasePath } from './paths';
import type { BujangView } from './paths';
import { JobsView } from './views/JobsView';
import { JobSubmitView } from './views/JobSubmitView';
import { JobDetailsView } from './views/JobDetails';
import { JobLogsView } from './views/JobLogs';
import { PipelineDetailsView, PipelinesView } from './views/PipelinesView';
import { ScheduledJobsView } from './views/ScheduledJobsView';
import { ProjectsView } from './views/ProjectsView';
import { AgentActivityView } from './views/AgentActivityView';
import { SettingsView } from './views/SettingsView';
import { JanitorView } from './views/JanitorView';
import { SetupView } from './views/SetupView';

export interface BujangRoutesOptions {
    /** Prefix the routes are mounted under, e.g. "/slurm". Must match BujangProvider's basePath. Default "". */
    basePath?: string;
    /** Only mount these views (default: all). */
    views?: BujangView[];
}

/** A plain route object, usable with <Route>, useRoutes() or createBrowserRouter(). */
export interface BujangRouteObject {
    id: BujangView;
    path: string;
    element: React.ReactElement;
}

const elements: Record<BujangView, () => React.ReactElement> = {
    jobs: () => <JobsView />,
    submitJob: () => <JobSubmitView />,
    jobDetails: () => <JobDetailsView />,
    jobLogs: () => <JobLogsView />,
    pipelines: () => <PipelinesView />,
    pipelineDetails: () => <PipelineDetailsView />,
    scheduled: () => <ScheduledJobsView />,
    projects: () => <ProjectsView />,
    agent: () => <AgentActivityView />,
    janitor: () => <JanitorView />,
    setup: () => <SetupView />,
    settings: () => <SettingsView />,
};

/**
 * Route objects for the default bujang URL layout under `basePath`:
 * /jobs, /jobs/submit, /jobrunner/:slurmJobId/:jrJobId, /joblogs/:slurmJobId/:jrJobId,
 * /pipelines, /pipelines/:pipelineName, /scheduled, /projects, /agent, /janitor, /setup, /settings.
 */
export function bujangRoutes(options: BujangRoutesOptions = {}): BujangRouteObject[] {
    const base = normalizeBasePath(options.basePath);
    const views = options.views ?? (Object.keys(defaultRoutePatterns) as BujangView[]);
    return views.map((id) => ({
        id,
        path: `${base}${defaultRoutePatterns[id]}`,
        element: elements[id](),
    }));
}

/** The same routes as <Route> elements, to drop inside a host's <Routes>. */
export function bujangRouteElements(options: BujangRoutesOptions = {}): React.ReactElement[] {
    return bujangRoutes(options).map((r) => <Route key={r.id} path={r.path} element={r.element} />);
}
