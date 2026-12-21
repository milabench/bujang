// Views
export { JobsView } from './views/JobsView';
export { DashboardsView, DashboardDetailsView } from './views/DashboardsView';
export { JobSubmitView } from './views/JobSubmitView';
export { JobDetailsView } from './views/JobDetails';
export { JobLogsView } from './views/JobLogs';
export { PipelinesView, PipelineDetailsView } from './views/PipelinesView';
export { PipelineGraph, pipelineMermaid, pipelineSteps } from './views/PipelineGraph';
export type { GraphStep } from './views/PipelineGraph';
export { ScheduledJobsView } from './views/ScheduledJobsView';
export { ProjectsView } from './views/ProjectsView';
export { ProjectDetailsView } from './views/ProjectDetailsView';
export { BujangProjectsNav, useBujangProjects } from './components/ProjectsNav';
export { BujangDashboardsNav } from './components/DashboardsNav';
export type { BujangDashboardsNavProps } from './components/DashboardsNav';
export { BujangOrganizerNav } from './components/OrganizerNav';
export type { BujangOrganizerNavProps } from './components/OrganizerNav';
export { OrganizerValuesView, OrganizerValueView } from './views/OrganizerValuesView';
export { CollectionOverview, CollectionTabs } from './views/CollectionView';
export { CollectionNotes } from './views/CollectionNotes';
export { Markdown } from './components/Markdown';
export { ComparePanel, CollectionJobs } from './views/OverviewPanels';
export type { BujangProjectsNavProps } from './components/ProjectsNav';
export { AgentActivityView, AgentBadge, McpHelp } from './views/AgentActivityView';
export { SettingsView } from './views/SettingsView';
export { JanitorView } from './views/JanitorView';
export { ClustersView } from './views/ClustersView';
export { SetupView } from './views/SetupView';
export { LinkableCard, useHashScroll } from './components/LinkableCard';
export { JobSubmissionForm } from './views/JobSubmit';
export type { JobSubmissionInitialData } from './views/JobSubmit';
export { LogDisplay } from './views/LogDisplay';
export { JobArtifactsCard } from './views/JobArtifacts';
export { JobImportantButton, JobGroupsButton, JobImportantStar } from './views/JobMarks';

// Extensions and the standalone app
export {
    defineBujangExtension,
    mergeExtensions,
    useBujangExtensions,
    BujangSlot,
    ExtensionBoundary,
    extensionCss,
    extensionNavItems,
    extensionRouteElements,
    BUILTIN_BLOCK_KINDS,
} from './extensions';
export type {
    BujangExtension,
    BujangExtensions,
    BujangBlockDefinition,
    BujangBlockProps,
    ExtensionBlock,
    BujangPageDefinition,
    BujangJobTabDefinition,
    BujangJobTabProps,
    BujangCardDefinition,
    BujangCardProps,
    BujangCardSlot,
    BujangTheme,
} from './extensions';
export { BujangApp } from './app/BujangApp';
export type { BujangAppProps } from './app/BujangApp';
export { importExtension, loadServerExtensions, shareModules, SHARED_MODULES } from './app/runtime';

// Provider, paths, routes
export { BujangProvider, useBujang, useBujangPaths } from './context';
export type { BujangProviderProps, BujangContextValue } from './context';
export { createBujangPaths, defaultRoutePatterns, normalizeBasePath, bujangNavItems, OPTIONAL_VIEWS, PROJECT_VIEWS, ORGANIZER_VIEWS } from './paths';
export type { BujangPaths, BujangView, BujangNavItem, BujangNavOptions } from './paths';
export { bujangRoutes, bujangRouteElements } from './routes';
export type { BujangRoutesOptions, BujangRouteObject } from './routes';

// Shared pieces
export { Tooltip } from './components/tooltip';
export type { TooltipProps } from './components/tooltip';
export { MonacoEditor } from './components/MonacoEditor';
export type { MonacoCodeEditor } from './components/MonacoEditor';
export { BujangToaster } from './components/toaster';
export { bujangToaster, setBujangToastHandler } from './toast';
export type { BujangToastOptions, BujangToastHandler } from './toast';
export { NO_JOB_ID, NO_JOB_STATE, NO_JR_JOB_ID } from './constants';
export {
    GROUP_PALETTES,
    GROUP_SWATCH_HEX,
    groupColorPalette,
    getGroupColors,
    setGroupColor,
    setDefaultGroupColors,
    useGroupColors,
} from './jobStatus';

// API client and types
export * from './api';
export type * from './types';
