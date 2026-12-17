import React from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useBujangPaths } from '../context';
import {
    Box,
    Heading,
    Text,
    VStack,
    HStack,
    Button,
    Group,
    Popover,
    Portal,
    Checkbox,
} from '@chakra-ui/react';
import { toaster } from '../toast';
import { LuChevronDown, LuPlus, LuRefreshCw, LuStar, LuTimer } from 'react-icons/lu';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    getSlurmJobs,
    getSlurmPersistedJobs,
    cancelSlurmJob,
    rerunSlurmJob,
    releaseSlurmJob,
    getOrganizers,
    getSyncStatus,
    syncNow,
    getSettings,
} from '../api';
import type { SlurmJob, PersitedJobInfo, ApiError, OrganizerGroups, SyncStatus, SettingsInfo } from '../types';
import { usePageTitle } from '../hooks/usePageTitle';
import { SshConnectButton } from '../components/SshConnectDialog';
import { JobsTable, fromActive, fromPersisted, mergeRows } from './JobsTable';
import { BujangSlot } from '../extensions';
import { SETTINGS_KEY } from './SettingsView';
import { NO_JOB_ID } from '../constants';

interface JobsViewProps {
    /** organizer filters always applied, not shown in the filter bar ({ projects: 'my-repo' }) */
    filters?: Record<string, string>;
    /** the heading (default "Jobs") */
    title?: React.ReactNode;
    /** the browser tab title (default "Jobs") */
    pageTitle?: string;
    /** shown under the heading */
    header?: React.ReactNode;
    /** where "Submit New Job" goes (default the Submit page) */
    submitPath?: string;
}

const AUTO_REFRESH_KEY = 'bujang-jobs-auto-refresh';
const AUTO_REFRESH_MS = 30_000;
/** while a sync runs, the index changes cluster by cluster: follow it closely */
const SYNCING_POLL_MS = 3_000;
/** On unless turned off on this browser: the page follows the background sync of the server */
function readAutoRefresh(): boolean {
    try {
        return localStorage.getItem(AUTO_REFRESH_KEY) !== '0';
    } catch {
        return true;
    }
}

/** "in 12s", "now" */
const until = (ts: number, now: number): string => {
    const s = Math.round(ts - now / 1000);
    if (s <= 0) return 'now';
    return s < 60 ? `in ${s}s` : `in ${Math.round(s / 60)} min`;
};

/** "12s ago", "3 min ago" */
const ago = (ts: number | null | undefined, now: number): string => {
    if (!ts) return 'never';
    const s = Math.max(0, Math.round(now / 1000 - ts));
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    return `${Math.round(s / 3600)} h ago`;
};

/** "clusters" -> "cluster": the label of an organizer's filter */
const filterLabel = (name: string) => (name.length > 3 && name.endsWith('s') ? name.slice(0, -1) : name);

/** "mila", "mila, lynx", "3 of 5": what a filter shows when closed */
const summary = (ticked: string[]): string => {
    if (ticked.length === 0) return 'all';
    if (ticked.length <= 2) return ticked.join(', ');
    return `${ticked.length} selected`;
};

/** One filter per organizer folder (clusters, experiments, ...): several of its values can be ticked
 * (the jobs under any of them); the choice is in the URL */
const OrganizerFilters: React.FC<{
    organizers: OrganizerGroups[];
    selected: Record<string, string[]>;
    onChange: (name: string, values: string[]) => void;
    onClear: () => void;
}> = ({ organizers, selected, onChange, onClear }) => {
    const shown = organizers.filter((o) => o.groups.length > 0 || selected[o.name]?.length);
    if (shown.length === 0) return null;
    return (
        <HStack gap={3} flexWrap="wrap">
            {shown.map((o) => {
                const ticked = selected[o.name] ?? [];
                const label = filterLabel(o.name);
                const counts = new Map(o.groups.map((g) => [g.value, g.jobs.length]));
                // a ticked value that has no job (any more) stays visible, to untick it
                const choices = [...o.groups.map((g) => g.value), ...ticked.filter((v) => !counts.has(v))];
                const on = ticked.length > 0;
                return (
                    <HStack key={o.name} gap={2}>
                        <Text fontSize="sm" color="var(--color-text-muted)">{label}:</Text>
                        <Popover.Root positioning={{ placement: 'bottom-start' }} lazyMount>
                            <Popover.Trigger asChild>
                                <Button
                                    size="xs"
                                    variant="outline"
                                    minW="120px"
                                    justifyContent="space-between"
                                    fontWeight="normal"
                                    borderColor={on ? 'var(--color-primary)' : undefined}
                                    color="var(--color-text)"
                                    aria-label={`Filter by ${label}`}
                                    title={on ? ticked.join('\n') : `Filter by ${label}`}
                                >
                                    <Text as="span" truncate maxW="220px">{summary(ticked)}</Text>
                                    <LuChevronDown />
                                </Button>
                            </Popover.Trigger>
                            <Portal>
                                <Popover.Positioner>
                                    <Popover.Content
                                        w="auto"
                                        minW="180px"
                                        maxW="320px"
                                        bg="var(--color-bg-card)"
                                        borderWidth="1px"
                                        borderColor="var(--color-border)"
                                    >
                                        <Popover.Body p={3}>
                                            <VStack align="stretch" gap={1.5} maxH="300px" overflowY="auto">
                                                {choices.map((v) => (
                                                    <Checkbox.Root
                                                        key={v}
                                                        size="sm"
                                                        checked={ticked.includes(v)}
                                                        onCheckedChange={(e) =>
                                                            onChange(o.name, e.checked ? [...ticked, v] : ticked.filter((t) => t !== v))
                                                        }
                                                    >
                                                        <Checkbox.HiddenInput />
                                                        <Checkbox.Control />
                                                        <Checkbox.Label color="var(--color-text)" fontSize="sm">
                                                            {v} <Text as="span" color="var(--color-text-muted)">({counts.get(v) ?? 0})</Text>
                                                        </Checkbox.Label>
                                                    </Checkbox.Root>
                                                ))}
                                            </VStack>
                                            {on && (
                                                <Button size="xs" variant="ghost" mt={2} color="var(--color-text-muted)" onClick={() => onChange(o.name, [])}>
                                                    Clear
                                                </Button>
                                            )}
                                        </Popover.Body>
                                    </Popover.Content>
                                </Popover.Positioner>
                            </Portal>
                        </Popover.Root>
                    </HStack>
                );
            })}
            {Object.keys(selected).length > 0 && (
                <Button size="xs" variant="ghost" onClick={onClear} color="var(--color-text-muted)">Clear filters</Button>
            )}
        </HStack>
    );
};

export const JobsView: React.FC<JobsViewProps> = ({ filters, title, pageTitle, header, submitPath }) => {
    usePageTitle(pageTitle ?? 'Jobs');

    const queryClient = useQueryClient();
    const navigate = useNavigate();
    const paths = useBujangPaths();

    const [autoRefresh, setAutoRefresh] = React.useState(readAutoRefresh);
    const toggleAutoRefresh = (on: boolean) => {
        try {
            localStorage.setItem(AUTO_REFRESH_KEY, on ? '1' : '0');
        } catch {
            // private mode: for this page only
        }
        setAutoRefresh(on);
    };
    // jobs_merged setting (Settings page, Display card): one table, or one for the active and one for the persisted jobs
    const { data: settings } = useQuery<SettingsInfo>({ queryKey: SETTINGS_KEY, queryFn: getSettings, staleTime: 60_000 });
    const merged = settings?.fields.jobs_merged?.value !== false;
    // Queries
    const invalidateJobs = React.useCallback(() => {
        queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
        queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
        queryClient.invalidateQueries({ queryKey: ['slurm-cluster-status'] });
        queryClient.invalidateQueries({ queryKey: ['bujang-organizers'] });
        queryClient.invalidateQueries({ queryKey: ['bujang-sync'] });
    }, [queryClient]);
    const refresh = useMutation({
        mutationFn: syncNow,
        onSettled: () => invalidateJobs(),
        onError: (error: ApiError) => {
            toaster.create({ title: 'Sync failed', description: error.message, type: 'error', duration: 6000 });
        },
    });

    const { data: sync } = useQuery<SyncStatus>({
        queryKey: ['bujang-sync'],
        queryFn: getSyncStatus,
        refetchOnWindowFocus: false,
        // follow a running sync (background or the Refresh button) closely, else every 10s
        refetchInterval: (q) => (refresh.isPending || (q.state.data?.running?.length ?? 0) > 0 ? SYNCING_POLL_MS : 10_000),
        retry: false,
    });
    const backgroundSyncing = (sync?.running?.length ?? 0) > 0;
    // a sync indexes each cluster as it is done: show the jobs as they change, not only after the round
    const syncing = refresh.isPending || (autoRefresh && backgroundSyncing);
    // the pages read the index the background sync keeps: refresh as often as it runs
    const refetchInterval = syncing
        ? SYNCING_POLL_MS
        : autoRefresh ? (sync?.interval ? sync.interval * 1000 : AUTO_REFRESH_MS) : false;
    // the background sync just finished: read its result now rather than at the next interval
    const wasSyncing = React.useRef(false);
    React.useEffect(() => {
        if (wasSyncing.current && !backgroundSyncing && autoRefresh) invalidateJobs();
        wasSyncing.current = backgroundSyncing;
    }, [backgroundSyncing, autoRefresh, invalidateJobs]);

    const { data: activeJobsData, isLoading: activeJobsLoading, error: activeJobsError } = useQuery({
        queryKey: ['slurm-jobs'],
        queryFn: getSlurmJobs,
        refetchOnWindowFocus: false,
        staleTime: 30000, // Consider data fresh for 30 seconds
        refetchInterval,
    });

    const { data: persistedJobsData, isLoading: persistedJobsLoading, error: persistedJobsError } = useQuery<PersitedJobInfo[]>({
        queryKey: ['slurm-persisted-jobs'],
        queryFn: getSlurmPersistedJobs,
        refetchOnWindowFocus: false,
        staleTime: 30000, // Consider data fresh for 30 seconds
        refetchInterval,
    });

    // re-render the "synced 12s ago" every few seconds
    const [now, setNow] = React.useState(() => Date.now());
    React.useEffect(() => {
        const timer = window.setInterval(() => setNow(Date.now()), 5000);
        return () => window.clearInterval(timer);
    }, []);

    const { data: organizers = [] } = useQuery<OrganizerGroups[]>({
        queryKey: ['bujang-organizers'],
        queryFn: getOrganizers,
        refetchOnWindowFocus: false,
        staleTime: 30000,
        refetchInterval,
        retry: false,
    });

    // ?clusters=mila&clusters=lynx&experiments=lr-sweep: the jobs under any ticked value of each organizer,
    // and under every organizer filtered
    const [params, setParams] = useSearchParams();
    // the fixed filters are not offered in the filter bar
    const shownOrganizers = React.useMemo(
        () => organizers.filter((o) => !filters?.[o.name]),
        [organizers, filters],
    );
    const organizerNames = React.useMemo(() => shownOrganizers.map((o) => o.name), [shownOrganizers]);
    const selected = React.useMemo(() => {
        const out: Record<string, string[]> = {};
        for (const name of organizerNames) {
            const values = params.getAll(name).filter(Boolean);
            if (values.length > 0) out[name] = values;
        }
        return out;
    }, [params, organizerNames]);
    const allowed = React.useMemo(() => {
        const fixed = Object.fromEntries(Object.entries(filters ?? {}).map(([name, value]) => [name, [value]]));
        const sets = Object.entries({ ...selected, ...fixed }).map(([name, values]) => {
            const groups = organizers.find((o) => o.name === name)?.groups ?? [];
            return new Set<string>(groups.filter((g) => values.includes(g.value)).flatMap((g) => g.jobs));
        });
        if (sets.length === 0) return null;
        const [first, ...rest] = sets;
        return new Set<string>([...first].filter((id) => rest.every((set) => set.has(id))));
    }, [selected, filters, organizers]);
    const setFilter = (name: string, value: string | string[]) => {
        const next = new URLSearchParams(params);
        next.delete(name);
        for (const v of Array.isArray(value) ? value : [value]) if (v) next.append(name, v);
        setParams(next, { replace: true });
    };
    const clearFilters = () => {
        const next = new URLSearchParams(params);
        organizerNames.forEach((name) => next.delete(name));
        next.delete('important');
        setParams(next, { replace: true });
    };

    // Separate active jobs and persisted jobs
    const allActiveJobs = activeJobsData || [];
    const allPersistedJobs = persistedJobsData || [];
    const activeJobs = allowed ? allActiveJobs.filter((job: SlurmJob) => !!job.jr_job_id && allowed.has(job.jr_job_id)) : allActiveJobs;
    const importantOnly = params.get('important') === '1';
    const persistedJobs = allPersistedJobs.filter(
        (job) => (!allowed || allowed.has(job.name)) && (!importantOnly || job.important),
    );
    const activeRows = React.useMemo(() => activeJobs.map(fromActive), [activeJobs]);
    const persistedRows = React.useMemo(() => persistedJobs.map(fromPersisted), [persistedJobs]);
    // the important filter only knows the job folders: a job only in squeue is not marked
    const allRows = React.useMemo(
        () => mergeRows(activeJobs, persistedJobs).filter((r) => !importantOnly || r.important),
        [activeJobs, persistedJobs, importantOnly],
    );
    // a job in squeue and in the job folders is one row
    const duplicates = React.useMemo(() => {
        const names = new Set(allPersistedJobs.map((p) => p.name));
        return allActiveJobs.filter((j: SlurmJob) => j.jr_job_id && names.has(j.jr_job_id)).length;
    }, [allActiveJobs, allPersistedJobs]);



    const cancelJobMutation = useMutation({
        mutationFn: cancelSlurmJob,
        onSuccess: (data) => {
            toaster.create({
                title: 'Job Cancelled',
                description: data.message || 'Job cancelled successfully',
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
            queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Cancellation Failed',
                description: error.message || 'Failed to cancel job',
                type: 'error',
                duration: 5000,
            });
        },
    });

    const releaseJobMutation = useMutation({
        mutationFn: releaseSlurmJob,
        onSuccess: (data) => {
            toaster.create({
                title: 'Job Released',
                description: data.message || 'Job released',
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Release Failed',
                description: error.message || 'Failed to release job',
                type: 'error',
                duration: 5000,
            });
        },
    });

    const rerunJobMutation = useMutation({
        mutationFn: rerunSlurmJob,
        onSuccess: (data) => {
            toaster.create({
                title: 'Job Rerun',
                description: data.message || 'Job rerun successfully',
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
            queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
            // open the logs of the new job
            if (data.jr_job_id) navigate(paths.jobLogs(data.job_id || NO_JOB_ID, data.jr_job_id));
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Error Rerunning Job',
                description: error.message || 'Failed to rerun job',
                type: 'error',
                duration: 5000,
            });
        },
    });



    const handleCancelJob = (jobId: string) => {
        if (window.confirm(`Are you sure you want to cancel job ${jobId}?`)) {
            cancelJobMutation.mutate(jobId);
        }
    };

    const handleRerunJob = (jrJobId: string) => {
        if (window.confirm(`Are you sure you want to rerun job ${jrJobId}?`)) {
            rerunJobMutation.mutate(jrJobId);
        }
    };
    const tableActions = {
        onCancel: handleCancelJob,
        onRelease: (jobId: string) => releaseJobMutation.mutate(jobId),
        onRerun: handleRerunJob,
        onGroup: (g: string) => setFilter('groups', g),
    };
    // quick filters, in the header of the (first) table; they apply to both tables when split
    const quickFilters = (
        <>
            <Button
                size="xs"
                variant={importantOnly ? 'solid' : 'outline'}
                colorPalette="yellow"
                onClick={() => setFilter('important', importantOnly ? '' : '1')}
                title="Only the jobs marked important"
            >
                <LuStar fill={importantOnly ? 'currentColor' : 'none'} /> Important
            </Button>
            <OrganizerFilters organizers={shownOrganizers} selected={selected} onChange={setFilter} onClear={clearFilters} />
        </>
    );



    return (
        <Box p={6} h="100%" bg="var(--color-bg-page)">
            <VStack align="stretch" gap={6} h="100%">

                {/* Header Section */}
                <Box>
                    <HStack justify="space-between" align="center">
                        <HStack gap={3} align="center">
                            <Heading size="xl" fontWeight="bold" color="var(--color-text)">
                                {title ?? 'Jobs'}
                            </Heading>
                            <SshConnectButton />
                        </HStack>

                        <HStack gap={3}>
                            <Button
                                onClick={() => navigate(submitPath ?? paths.submitJob())}
                                size="sm"
                                fontWeight="medium"
                                bg="var(--color-primary)"
                                color="var(--color-primary-text)"
                                _hover={{ bg: 'var(--color-primary-hover)' }}
                            >
                                <LuPlus style={{ marginRight: '4px', fontSize: '16px' }} />
                                Submit New Job
                            </Button>

                            {/* Refresh and its auto refresh toggle as one control; the sync time hangs below it
                                (absolute: it does not move the buttons) */}
                            <Box position="relative">
                                <Group attached>
                                    <Button
                                        variant="outline"
                                        onClick={() => refresh.mutate()}
                                        title="rsync the clusters with active jobs now"
                                        loading={refresh.isPending || activeJobsLoading || persistedJobsLoading}
                                        size="sm"
                                        fontWeight="medium"
                                    >
                                        <LuRefreshCw style={{ marginRight: '4px', fontSize: '16px' }} />
                                        Refresh
                                    </Button>
                                    <Button
                                        variant={autoRefresh ? 'solid' : 'outline'}
                                        bg={autoRefresh ? 'var(--color-primary)' : undefined}
                                        color={autoRefresh ? 'var(--color-primary-text)' : 'var(--color-text-muted)'}
                                        _hover={autoRefresh ? { bg: 'var(--color-primary-hover)' } : undefined}
                                        onClick={() => toggleAutoRefresh(!autoRefresh)}
                                        aria-pressed={autoRefresh}
                                        aria-label="Auto refresh every 30 seconds"
                                        title={autoRefresh
                                            ? `Auto refresh is on (every ${sync?.interval ?? 30}s): click to stop`
                                            : `Refresh the jobs every ${sync?.interval ?? 30} seconds`}
                                        size="sm"
                                        px={2}
                                        fontWeight="medium"
                                    >
                                        <LuTimer style={{ fontSize: '16px' }} />
                                        30s
                                    </Button>
                                </Group>
                                {sync && (
                                    <Text
                                        position="absolute"
                                        top="100%"
                                        right={0}
                                        mt={0.5}
                                        fontSize="xs"
                                        color="var(--color-text-muted)"
                                        whiteSpace="nowrap"
                                        title={sync.interval ? `The server syncs the clusters with active jobs every ${sync.interval}s` : undefined}
                                    >
                                        {sync.running && sync.running.length > 0
                                            ? `syncing ${sync.running.join(', ')}…`
                                            : <>synced {ago(sync.last ?? sync.scanned, now)}{sync.next ? ` · next ${until(sync.next, now)}` : ''}</>}
                                    </Text>
                                )}
                            </Box>
                        </HStack>
                    </HStack>
                </Box>
                {header}
                <BujangSlot slot="jobs.top" />


                {merged ? (
                    <JobsTable
                        title=""
                        rows={allRows}
                        total={allActiveJobs.length + allPersistedJobs.length - duplicates}
                        loading={persistedJobsLoading}
                        // squeue failing (a cluster out of reach) does not hide the jobs of the local cache
                        error={persistedJobsError || (allRows.length === 0 ? activeJobsError : null)}
                        empty="No jobs found"
                        emptyHint="Submit a new job to get started"
                        cardProps={{ flex: '1', minH: '300px', display: 'flex', flexDirection: 'column' }}
                        quickFilters={quickFilters}
                        {...tableActions}
                    />
                ) : (
                    <>
                        <JobsTable
                            title="Active Jobs"
                            rows={activeRows}
                            total={allActiveJobs.length}
                            loading={activeJobsLoading}
                            error={activeJobsError}
                            empty="No active jobs found"
                            emptyHint="Submit a new job to get started"
                            maxH="35vh"
                            quickFilters={quickFilters}
                            {...tableActions}
                        />
                        <JobsTable
                            title="Persisted Jobs"
                            rows={persistedRows}
                            total={allPersistedJobs.length}
                            loading={persistedJobsLoading}
                            error={persistedJobsError}
                            empty="No persisted jobs found"
                            emptyHint="Completed jobs will appear here"
                            cardProps={{ flex: '1', minH: '300px', display: 'flex', flexDirection: 'column' }}
                            {...tableActions}
                        />
                    </>
                )}


            </VStack>
        </Box>
    );
};



