import React from 'react';
import { Route } from 'react-router-dom';
import { ORGANIZER_VIEWS, PROJECT_VIEWS, defaultRoutePatterns, normalizeBasePath } from './paths';
import type { BujangView } from './paths';
import { JobsView } from './views/JobsView';
import { DashboardDetailsView, DashboardsView } from './views/DashboardsView';
import { JobSubmitView } from './views/JobSubmitView';
import { JobDetailsView } from './views/JobDetails';
import { JobLogsView } from './views/JobLogs';
import { PipelineDetailsView, PipelinesView } from './views/PipelinesView';
import { ScheduledJobsView } from './views/ScheduledJobsView';
import { ProjectsView } from './views/ProjectsView';
import { ProjectDetailsView } from './views/ProjectDetailsView';
import { OrganizerValueView, OrganizerValuesView } from './views/OrganizerValuesView';
import { AgentActivityView } from './views/AgentActivityView';
import { SettingsView } from './views/SettingsView';
import { JanitorView } from './views/JanitorView';
import { ClustersView } from './views/ClustersView';
import { SetupView } from './views/SetupView';

export interface BujangRoutesOptions {
    /** Prefix the routes are mounted under, e.g. "/slurm". Must match BujangProvider's basePath. Default "". */
    basePath?: string;
    /** Only mount these views (default: all but the optional ones). */
    views?: BujangView[];
    /** Mount the Projects views too (/projects, /projects/:projectName), see BujangProjectsNav. Default false. */
    projects?: boolean;
    /** Mount the experiments and groups pages too (/experiments[/:value], /groups[/:value]), see BujangOrganizerNav. */
    organizers?: boolean;
}

/** A plain route object, usable with <Route>, useRoutes() or createBrowserRouter(). */
export interface BujangRouteObject {
    id: BujangView;
    path: string;
    element: React.ReactElement;
}

const elements: Record<BujangView, () => React.ReactElement> = {
    jobs: () => <JobsView />,
    dashboards: () => <DashboardsView />,
    dashboardDetails: () => <DashboardDetailsView />,
    submitJob: () => <JobSubmitView />,
    jobDetails: () => <JobDetailsView />,
    jobLogs: () => <JobLogsView />,
    pipelines: () => <PipelinesView />,
    pipelineDetails: () => <PipelineDetailsView />,
    scheduled: () => <ScheduledJobsView />,
    projects: () => <ProjectsView />,
    projectDetails: () => <ProjectDetailsView />,
    experiments: () => <OrganizerValuesView organizer="experiments" />,
    experimentDetails: () => <OrganizerValueView organizer="experiments" />,
    groups: () => <OrganizerValuesView organizer="groups" />,
    groupDetails: () => <OrganizerValueView organizer="groups" />,
    agent: () => <AgentActivityView />,
    clusters: () => <ClustersView />,
    janitor: () => <JanitorView />,
    setup: () => <SetupView />,
    settings: () => <SettingsView />,
};

/**
 * Route objects for the default bujang URL layout under `basePath`:
 * /jobs, /jobs/submit, /jobrunner/:slurmJobId/:jrJobId, /joblogs/:slurmJobId/:jrJobId,
 * /pipelines, /pipelines/:pipelineName, /scheduled, /agent, /clusters, /janitor, /setup, /settings; with `projects`,
 * /projects and /projects/:projectName.
 */
export function bujangRoutes(options: BujangRoutesOptions = {}): BujangRouteObject[] {
    const base = normalizeBasePath(options.basePath);
    const views = options.views
        ?? (Object.keys(defaultRoutePatterns) as BujangView[]).filter(
            (v) => (options.projects || !PROJECT_VIEWS.includes(v)) && (options.organizers || !ORGANIZER_VIEWS.includes(v)),
        );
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
