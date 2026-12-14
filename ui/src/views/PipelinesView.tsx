import React, { useState } from 'react';
import { Tooltip } from '../components/tooltip'
import { CLIP, ClipText } from '../components/ClipText'
import { statusPalette } from '../jobStatus'
import {
    Box,
    Heading,
    Text,
    VStack,
    HStack,
    Button,
    Table,
    Badge,
    Alert,
    Card,
    Flex,
    Spacer,
    Link,
    Input,
    InputGroup
} from '@chakra-ui/react';
import { Link as RouterLink, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useBujangPaths } from '../context';
import { COMPACT_ROWS, NO_JOB_ID } from '../constants';
import { toaster } from '../toast';
import { LuArrowLeft, LuCalendar, LuPencil, LuPlay, LuPlus, LuSearch } from 'react-icons/lu';
import ScheduleDialog from './ScheduleDialog';
import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    getSlurmProfiles,
    getSlurmTemplates,
    getPipelineTemplatesList,
    savePipelineToFile,
    loadPipelineFromFile,
    runPipelineTemplate,
    createScheduledJob,
    getPipelineRuns,
    getPipelineRunStatus,
    getSlurmJobStdoutFull,
    getSlurmJobStderrFull,
    getSlurmJobStdoutSize,
    getSlurmJobStderrSize
} from '../api';
import { LogDisplay } from './LogDisplay';
import type {
    PipelineNode,
    ApiError,
    PipelineRunResponse,
    PipelineRunSummary,
    PipelineRunStatus,
    PipelineRunStep,
    PipelineRunState
} from '../types';
import { AgentBadge } from './AgentActivityView';
import { PipelineBuilder } from './PipelineEditor';
import type { PipelineTemplateFileData } from './PipelineEditor';
import { usePageTitle } from '../hooks/usePageTitle';

// Step states: sacct/squeue states for slurm steps (HELD = waiting on an ssh step),
// runner states for ssh steps (data mover)
/** the label of a step without the step name it starts with ("sweep EPOCHS=1" of step "sweep" -> "EPOCHS=1") */
const labelRest = (label: string, name: string): string => {
    const rest = label.startsWith(`${name} `) ? label.slice(name.length + 1).trim() : label;
    return rest || label;
};

// the colors of the jobs list (jobStatus.ts)
const stepStateColor = (state?: string): string => statusPalette(state);

const runStateColor = (status?: string, state?: string): string => {
    if (status === 'submitting') return 'yellow';
    if (status === 'failed') return 'red';
    switch (state) {
        case 'completed': return 'green';
        case 'failed': return 'red';
        case 'failing': return 'orange';
        case 'running': return 'blue';
        default: return 'gray';
    }
};

const JobLogsLink: React.FC<{ jobId?: string | null; slurmJobId?: string | null; children: React.ReactNode }> = ({ jobId, slurmJobId, children }) => {
    const paths = useBujangPaths();
    if (!jobId) return <>{children}</>;
    // ssh steps have no slurm id, the log page reads their job folder
    return (
        <Link asChild colorPalette="blue" variant="underline">
            <RouterLink to={paths.jobLogs(slurmJobId || NO_JOB_ID, jobId)}>{children}</RouterLink>
        </Link>
    );
};

const isRunOver = (run?: PipelineRunStatus): boolean =>
    !!run && (run.status === 'failed' || run.state === 'completed' || run.state === 'failed');

/** A row of the steps table: a group of the definition, or one of its jobs with the step it became */
type StepRow =
    | { kind: 'group'; node: Exclude<PipelineNode, { type: 'job' }>; depth: number; marker: string; steps: PipelineRunStep[] }
    | { kind: 'job'; node?: PipelineNode; step?: PipelineRunStep; depth: number; marker: string };

const countJobs = (node: PipelineNode): number =>
    node.type === 'job' ? 1 : (node.jobs || []).reduce((n, child) => n + countJobs(child), 0);

/**
 * The definition as indented rows, its jobs paired with the steps of the run (the server lists the steps
 * in the order of the definition). Without a definition that matches the steps: the steps, flat.
 */
const stepRows = (definition: PipelineNode | null | undefined, steps: PipelineRunStep[]): StepRow[] => {
    if (!definition || (steps.length > 0 && countJobs(definition) !== steps.length)) {
        return steps.map((step) => ({ kind: 'job', step, depth: 0, marker: '' }));
    }
    const out: StepRow[] = [];
    let next = 0;
    const walk = (node: PipelineNode, depth: number, marker: string) => {
        if (node.type === 'job') {
            out.push({ kind: 'job', node, step: steps[next++], depth, marker });
            return;
        }
        const first = next;
        const row: StepRow = { kind: 'group', node, depth, marker, steps: [] };
        out.push(row);
        (node.jobs || []).forEach((child, i) => walk(child, depth + 1, node.type === 'sequential' ? `${i + 1}.` : '•'));
        row.steps = steps.slice(first, next);
    };
    walk(definition, 0, '');
    return out;
};

/** The last part of a step id without its position: "1.Sizing/0.lynx_sizing" -> "lynx_sizing" */
const stepName = (step?: string): string => (step ?? '').split('/').pop()!.replace(/^\d+\./, '');

/** "12/20 COMPLETED, 3 RUNNING": the states of the steps of a group, most frequent first */
const groupSummary = (steps: PipelineRunStep[]): string => {
    if (steps.length === 0) return '';
    const counts: Record<string, number> = {};
    for (const step of steps) counts[step.state || 'UNKNOWN'] = (counts[step.state || 'UNKNOWN'] || 0) + 1;
    return Object.entries(counts)
        .sort((a, b) => b[1] - a[1])
        .map(([state, n], i) => (i === 0 ? `${n}/${steps.length} ${state}` : `${n} ${state}`))
        .join(', ');
};

// a step writing its logs (their view refreshes), a step whose job has not started (no logs yet)
const ACTIVE_STEP_STATES = ['RUNNING', 'COMPLETING', 'CONFIGURING', 'STARTING'];
const WAITING_STEP_STATES = ['PENDING', 'HELD', 'SUBMITTED'];

/** The step shown when none was picked: the running one, else the first that failed */
const defaultStep = (steps: PipelineRunStep[]): PipelineRunStep | undefined =>
    steps.find((step) => ACTIVE_STEP_STATES.includes(step.state || ''))
    ?? steps.find((step) => stepStateColor(step.state) === 'red');

const formatFileSize = (bytes: number): string => {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
};

const DetailField: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
    <HStack align="flex-start" gap={3} fontSize="xs">
        <Text minW="88px" color="var(--color-text-muted)">{label}</Text>
        <Box fontFamily="mono" color="var(--color-text)" minW={0} wordBreak="break-word">{children}</Box>
    </HStack>
);

/** One step of a run: what it runs, where, and its stdout / stderr */
const PipelineStepDetails: React.FC<{ step: PipelineRunStep; following: boolean; onFollow: () => void }> = ({ step, following, onFollow }) => {
    const paths = useBujangPaths();
    const state = step.state || 'UNKNOWN';
    const active = ACTIVE_STEP_STATES.includes(state);
    const waiting = WAITING_STEP_STATES.includes(state);
    const slurmJobId = step.executor === 'ssh' ? null : step.slurm_jobid;
    const env = Object.entries(step.env || {});

    return (
        <VStack align="stretch" gap={3} p={4} borderRadius="md" border="1px solid" borderColor="var(--color-border)" bg="var(--color-bg-page)">
            <HStack gap={3} flexWrap="wrap">
                <Heading size="sm" color="var(--color-text)" fontFamily="mono">{stepName(step.step) || step.job_id}</Heading>
                <Badge colorPalette={stepStateColor(step.state)}>{state}</Badge>
                {step.job_label && <Text fontSize="sm" color="var(--color-text-muted)">{step.job_label}</Text>}
                <Spacer />
                {following ? (
                    <Text fontSize="xs" color="var(--color-text-muted)">
                        {active ? 'following the running step' : 'no step running: the first that failed'}
                    </Text>
                ) : (
                    <Button size="xs" variant="outline" onClick={onFollow} borderColor="var(--color-border)" color="var(--color-text)">
                        Follow the running step
                    </Button>
                )}
                {step.job_id && (
                    <Button asChild size="xs" variant="outline" borderColor="var(--color-border)" color="var(--color-text)">
                        <RouterLink to={paths.jobLogs(slurmJobId || NO_JOB_ID, step.job_id)}>Open the job page</RouterLink>
                    </Button>
                )}
            </HStack>

            <VStack align="stretch" gap={1}>
                {step.step && <DetailField label="Step">{step.step}</DetailField>}
                <DetailField label="Runs on">
                    {step.executor === 'ssh' ? `ssh ${step.host ?? ''}` : `slurm ${step.slurm_jobid ?? '-'}`}
                    {step.cluster && <Text as="span" color="var(--color-text-muted)"> on {step.cluster}</Text>}
                </DetailField>
                <DetailField label="Profile">{step.profile}</DetailField>
                <DetailField label="Script">{step.script}</DetailField>
                {step.job_id && <DetailField label="Job folder">{step.job_id}</DetailField>}
                {step.sweep && <DetailField label="Sweep">{step.sweep_key ? `${step.sweep_key}=${step.sweep}` : step.sweep}</DetailField>}
                {step.after && step.after.length > 0 && <DetailField label="After">{step.after.join(', ')}</DetailField>}
                {env.length > 0 && (
                    <DetailField label="Environment">
                        {env.map(([key, value]) => <Text key={key}>{key}={value}</Text>)}
                    </DetailField>
                )}
            </VStack>

            {!step.job_id ? (
                <Text fontSize="sm" color="var(--color-text-muted)">Not submitted yet: no logs.</Text>
            ) : waiting ? (
                <Text fontSize="sm" color="var(--color-text-muted)">The job has not started yet: no logs.</Text>
            ) : (
                // keyed by job: the logs of another step start from scratch
                <Flex key={step.job_id} gap={4} direction={{ base: 'column', lg: 'row' }} h={{ base: '760px', lg: '440px' }}>
                    <LogDisplay
                        logType="stdout"
                        jrJobId={step.job_id}
                        isJobFinished={!active}
                        formatFileSize={formatFileSize}
                        fetchLogData={getSlurmJobStdoutFull}
                        getSlurmJobLogSize={getSlurmJobStdoutSize}
                    />
                    <LogDisplay
                        logType="stderr"
                        jrJobId={step.job_id}
                        isJobFinished={!active}
                        formatFileSize={formatFileSize}
                        fetchLogData={getSlurmJobStderrFull}
                        getSlurmJobLogSize={getSlurmJobStderrSize}
                    />
                </Flex>
            )}
        </VStack>
    );
};

// Progress of one run: steps with their state and the pipeline log, refreshed until it is over
const PipelineRunProgress: React.FC<{ runId: string }> = ({ runId }) => {
    // ?step=<job id>: the step picked in the table; none: the running step (else the first that failed)
    const [params, setParams] = useSearchParams();
    const pickedStep = params.get('step');
    const pickStep = (jobId: string | null) => setParams((current) => {
        const next = new URLSearchParams(current);
        if (jobId) next.set('step', jobId);
        else next.delete('step');
        return next;
    }, { replace: true });

    const { data: run, error, dataUpdatedAt, isFetching } = useQuery<PipelineRunStatus, ApiError>({
        queryKey: ['pipeline-run', runId],
        queryFn: () => getPipelineRunStatus(runId),
        refetchInterval: (query) => {
            const current = query.state.data;
            if (isRunOver(current)) return false;
            return current?.status === 'submitting' ? 3000 : 10000;
        },
    });

    // the sweep variables of the steps: one column with their values, named after the variable when there is one
    const sweepKeys = [...new Set((run?.steps ?? []).map((step) => step.sweep_key).filter(Boolean) as string[])];

    const logRef = React.useRef<HTMLPreElement | null>(null);
    React.useEffect(() => {
        // follow the end of the log
        if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
    }, [run?.log]);

    if (error) {
        return (
            <Alert.Root status="error">
                <Alert.Indicator />
                <Alert.Content>
                    <Alert.Description>Failed to load run {runId}: {error.message}</Alert.Description>
                </Alert.Content>
            </Alert.Root>
        );
    }
    if (!run) {
        return <Text color="var(--color-text-muted)">Loading {runId}...</Text>;
    }

    const label = run.status === 'submitted' ? (run.state || 'unknown') : run.status;
    const steps = run.steps ?? [];
    const picked = pickedStep ? steps.find((step) => step.job_id === pickedStep) : undefined;
    const selected = picked ?? defaultStep(steps);

    return (
        <VStack align="stretch" gap={4}>
            <HStack gap={3} flexWrap="wrap">
                <Heading size="md" color="var(--color-text)">{run.name || runId}</Heading>
                <Badge colorPalette={runStateColor(run.status, run.state)} size="lg">{label}</Badge>
                <AgentBadge tag={run.agent} />
                <Text fontFamily="mono" fontSize="sm" color="var(--color-text-muted)">{runId}</Text>
                <Spacer />
                <Text fontSize="xs" color="var(--color-text-muted)">
                    {isRunOver(run) ? 'finished, ' : isFetching ? 'refreshing... ' : 'refreshes every 10s, '}
                    updated {new Date(dataUpdatedAt).toLocaleTimeString()}
                </Text>
            </HStack>

            {run.status === 'submitting' && (
                <Text color="var(--color-text-muted)">Submitting the jobs (uploads and data mover steps take a few seconds each)...</Text>
            )}

            {run.status === 'failed' && (
                <Alert.Root status="error">
                    <Alert.Indicator />
                    <Alert.Content>
                        <Alert.Title>Submission failed, the jobs already submitted were cancelled</Alert.Title>
                        <Alert.Description>{run.error}</Alert.Description>
                    </Alert.Content>
                </Alert.Root>
            )}

            {run.steps && run.steps.length > 0 && (
                <Table.Root size="sm" variant="outline" css={COMPACT_ROWS}>
                    <Table.Header>
                        <Table.Row>
                            <Table.ColumnHeader>Step</Table.ColumnHeader>
                            {sweepKeys.length > 0 && (
                                <Table.ColumnHeader fontFamily="mono">
                                    {sweepKeys.length === 1 ? sweepKeys[0] : 'Sweep'}
                                </Table.ColumnHeader>
                            )}
                            {/* small screens: shown in the details of the step (below the table) only */}
                            <Table.ColumnHeader hideBelow="xl">Runs on</Table.ColumnHeader>
                            <Table.ColumnHeader>State</Table.ColumnHeader>
                            <Table.ColumnHeader hideBelow="2xl">Job folder</Table.ColumnHeader>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {stepRows(run.definition, run.steps).map((row, index) => {
                            const indent = (
                                <Text as="span" display="inline-block" minW="1.6em" color="var(--color-text-muted)" fontFamily="mono" fontSize="xs">
                                    {row.marker}
                                </Text>
                            );
                            if (row.kind === 'group') {
                                return (
                                    <Table.Row key={`group-${index}`} bg="var(--color-bg-page)">
                                        <Table.Cell pl={`${12 + row.depth * 20}px`} whiteSpace="nowrap">
                                            {indent}
                                            <Badge size="sm" variant="outline" mr={2} textTransform="capitalize">{row.node.type}</Badge>
                                            <ClipText as="span" display="inline-block" verticalAlign="bottom" text={row.node.name} maxW={CLIP.name} fontWeight="semibold" fontSize="sm" />
                                        </Table.Cell>
                                        <Table.Cell colSpan={sweepKeys.length > 0 ? 4 : 3} fontSize="xs" color="var(--color-text-muted)">
                                            {groupSummary(row.steps)}
                                        </Table.Cell>
                                    </Table.Row>
                                );
                            }
                            const step = row.step;
                            if (!step) return null;
                            // in the tree the parents are the rows above: "1.Sizing/0.lynx_sizing" -> "lynx_sizing"
                            const name = row.node ? stepName(step.step) : step.step;
                            const isSelected = !!selected && selected === step;
                            return (
                                <Table.Row
                                    key={step.job_id || step.step || index}
                                    // the step shown below the table
                                    bg={isSelected ? 'var(--color-bg-hover)' : undefined}
                                    boxShadow={isSelected ? 'inset 3px 0 0 var(--color-primary)' : undefined}
                                >
                                    <Table.Cell fontFamily="mono" fontSize="xs" pl={`${12 + row.depth * 20}px`} whiteSpace="nowrap">
                                        {indent}
                                        {/* the step name shows the step below the table, the job folder opens the job page */}
                                        <Tooltip content={step.step} disabled={name === step.step}>
                                            {step.job_id ? (
                                                <Link asChild colorPalette="blue" variant="underline" fontWeight={isSelected ? 'semibold' : undefined} verticalAlign="bottom">
                                                    <button type="button" onClick={() => pickStep(step.job_id!)}>
                                                        <ClipText as="span" display="inline-block" verticalAlign="bottom" text={name} maxW={CLIP.short} />
                                                    </button>
                                                </Link>
                                            ) : <ClipText as="span" display="inline-block" verticalAlign="bottom" text={name} maxW={CLIP.short} />}
                                        </Tooltip>
                                        {/* the display name, clipped (the full label on hover), without the step name it repeats */}
                                        {step.job_label && (
                                            <ClipText
                                                as="span"
                                                display="inline-block"
                                                verticalAlign="bottom"
                                                ml={2}
                                                fontFamily="body"
                                                color="var(--color-text-muted)"
                                                text={labelRest(step.job_label, name ?? '')}
                                                title={step.job_label}
                                                maxW={CLIP.name}
                                            />
                                        )}
                                    </Table.Cell>
                                    {sweepKeys.length > 0 && (
                                        <Table.Cell fontFamily="mono" fontSize="xs">
                                            {step.sweep
                                                ? <>{step.sweep}{sweepKeys.length > 1 && <Text as="span" color="var(--color-text-muted)"> ({step.sweep_key})</Text>}</>
                                                : <Text as="span" color="var(--color-text-muted)">-</Text>}
                                        </Table.Cell>
                                    )}
                                    <Table.Cell fontSize="xs" whiteSpace="nowrap" hideBelow="xl">
                                        {step.executor === 'ssh' ? `ssh ${step.host}` : `slurm ${step.slurm_jobid ?? '-'}`}
                                        <ClipText
                                            as="span"
                                            display="inline-block"
                                            verticalAlign="bottom"
                                            ml={1}
                                            color="var(--color-text-muted)"
                                            text={`(${step.profile})`}
                                            maxW={CLIP.short}
                                        />
                                    </Table.Cell>
                                    <Table.Cell>
                                        <Badge colorPalette={stepStateColor(step.state)}>{step.state || 'UNKNOWN'}</Badge>
                                    </Table.Cell>
                                    <Table.Cell fontFamily="mono" fontSize="xs" color="var(--color-text-muted)" hideBelow="2xl">
                                        <JobLogsLink jobId={step.job_id} slurmJobId={step.executor === 'ssh' ? null : step.slurm_jobid}>
                                            <ClipText text={step.job_id} maxW={CLIP.badge} />
                                        </JobLogsLink>
                                    </Table.Cell>
                                </Table.Row>
                            );
                        })}
                    </Table.Body>
                </Table.Root>
            )}

            {selected ? (
                <PipelineStepDetails step={selected} following={!picked} onFollow={() => pickStep(null)} />
            ) : steps.length > 0 && (
                <Text fontSize="xs" color="var(--color-text-muted)">Select a step to see its details and its logs.</Text>
            )}

            {run.status === 'submitted' && (
                <Box>
                    <Text fontWeight="semibold" mb={2} color="var(--color-text)">pipeline.log</Text>
                    <Box
                        as="pre"
                        ref={logRef}
                        fontFamily="mono"
                        fontSize="xs"
                        whiteSpace="pre-wrap"
                        wordBreak="break-word"
                        maxH="420px"
                        overflowY="auto"
                        p={3}
                        borderRadius="md"
                        border="1px solid"
                        borderColor="var(--color-border)"
                        bg="var(--color-bg-page)"
                        color="var(--color-text)"
                    >
                        {run.log || '(empty)'}
                    </Box>
                </Box>
            )}
        </VStack>
    );
};

const formatStarted = (started: number) => new Date(started * 1000).toLocaleString();

/** The runs of a saved pipeline: started from it, or (runs before `template` was kept) with its name */
const runsOf = (runs: PipelineRunSummary[], name: string, pipelineName?: string): PipelineRunSummary[] =>
    runs.filter((run) => (run.template ? run.template === name : run.name === (pipelineName || name)));

const usePipelineRuns = () => useQuery<PipelineRunSummary[], ApiError>({
    queryKey: ['pipeline-runs'],
    queryFn: getPipelineRuns,
    refetchInterval: 15000,
});

const OVER_STATES: (PipelineRunState | null | undefined)[] = ['completed', 'failed'];

// the server reads the state of a run from the local job index: none yet is "submitted" only for a new run
const JUST_SUBMITTED_S = 15 * 60;

/** What a run shows: the submission when it is not submitted, else the state of its jobs */
const runLabel = (run: PipelineRunSummary, state?: PipelineRunState | null): string =>
    run.status !== 'submitted' ? run.status
        : (state || (Date.now() / 1000 - run.started < JUST_SUBMITTED_S ? 'submitted' : 'unknown'));

// runs older than this are not polled: their jobs may be gone from sacct, they would look running forever
const LIVE_RUN_MAX_AGE_S = 3 * 24 * 3600;
const LIVE_RUN_MAX = 5;

/**
 * The state of the jobs of the listed runs. The runs list only has the state saved the last time a run's
 * progress was read: the recent runs that are not over are read here (same query, so same cache, as the
 * progress of the run shown) until they are.
 */
const useLiveRunStates = (runs: PipelineRunSummary[]): Record<string, PipelineRunState | null | undefined> => {
    const now = Date.now() / 1000;
    const live = runs
        .filter((run) => run.status !== 'failed' && !OVER_STATES.includes(run.state) && now - run.started < LIVE_RUN_MAX_AGE_S)
        .slice(0, LIVE_RUN_MAX);
    const results = useQueries({
        queries: live.map((run) => ({
            queryKey: ['pipeline-run', run.run_id],
            queryFn: () => getPipelineRunStatus(run.run_id),
            refetchInterval: (query: { state: { data?: PipelineRunStatus } }) => (isRunOver(query.state.data) ? false : 15000),
        })),
    });
    const out: Record<string, PipelineRunState | null | undefined> = {};
    for (const run of runs) out[run.run_id] = run.state;
    live.forEach((run, index) => {
        const data = results[index]?.data;
        if (data?.state && data.state !== 'unknown') out[run.run_id] = data.state;
    });
    return out;
};

const formatAgo = (epoch: number): string => {
    const s = Math.max(0, Date.now() / 1000 - epoch);
    if (s < 60) return 'just now';
    if (s < 3600) return `${Math.floor(s / 60)} min ago`;
    if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
    if (s < 30 * 86400) return `${Math.floor(s / 86400)} d ago`;
    return new Date(epoch * 1000).toLocaleDateString();
};

const usePipelineDefinition = (name: string) => useQuery<PipelineTemplateFileData, ApiError>({
    queryKey: ['pipeline-definition', name],
    queryFn: async () => (await loadPipelineFromFile(name)) as PipelineTemplateFileData,
    enabled: !!name,
    retry: false,
});

const countSteps = (node?: PipelineNode): number => {
    if (!node) return 0;
    if (node.type === 'job') return 1;
    return (node.jobs || []).reduce((n, child) => n + countSteps(child), 0);
};

/** The editor dialog with what it needs; `onSaved` gets the name the pipeline was saved under */
const PipelineEditor: React.FC<{
    isOpen: boolean;
    onClose: () => void;
    loaded?: PipelineTemplateFileData | null;
    onSaved?: (name: string) => void;
}> = ({ isOpen, onClose, loaded, onSaved }) => {
    const queryClient = useQueryClient();
    const { data: profiles = [] } = useQuery({ queryKey: ['slurm-profiles'], queryFn: getSlurmProfiles, enabled: isOpen });
    const { data: templates = [] } = useQuery({ queryKey: ['slurm-templates'], queryFn: getSlurmTemplates, enabled: isOpen });

    const save = useMutation({
        mutationFn: savePipelineToFile,
        onSuccess: (_, data) => {
            queryClient.invalidateQueries({ queryKey: ['pipeline-template-files'] });
            queryClient.invalidateQueries({ queryKey: ['pipeline-definition', data.name] });
            toaster.create({ title: `Pipeline ${data.name} saved`, type: 'success', duration: 3000 });
            onSaved?.(data.name);
        },
        onError: (error: ApiError) => {
            toaster.create({ title: 'Failed to save the pipeline', description: error.message, type: 'error', duration: 5000 });
        },
    });

    return (
        <PipelineBuilder
            isOpen={isOpen}
            onClose={onClose}
            profiles={profiles}
            templates={templates}
            loadedTemplateData={loaded}
            onSaveTemplate={(data) => save.mutate(data)}
        />
    );
};

const RunButton: React.FC<{ name: string; onStarted: (run: PipelineRunResponse) => void; size?: 'xs' | 'sm' | 'md' }> = ({ name, onStarted, size = 'sm' }) => {
    const queryClient = useQueryClient();
    const run = useMutation({
        mutationFn: (pipeline: string) => runPipelineTemplate(pipeline),
        onSuccess: (data) => {
            queryClient.invalidateQueries({ queryKey: ['pipeline-runs'] });
            toaster.create({ title: `Pipeline ${data.name} started`, description: `Run ${data.run_id}: submitting the jobs`, type: 'info', duration: 4000 });
            onStarted(data);
        },
        onError: (error: ApiError) => {
            toaster.create({ title: 'Failed to run the pipeline', description: error.message, type: 'error', duration: 8000 });
        },
    });
    return (
        <Tooltip content="Submit every job of the pipeline with its dependencies">
            <Button
                size={size}
                onClick={(e) => { e.stopPropagation(); run.mutate(name); }}
                loading={run.isPending}
                bg="var(--color-primary)"
                color="var(--color-primary-text)"
                _hover={{ bg: 'var(--color-primary-hover)' }}
                fontWeight="medium"
            >
                <LuPlay /> Run
            </Button>
        </Tooltip>
    );
};

/** Schedule: a scheduled job that starts this saved pipeline (Scheduled Jobs page) */
const ScheduleButton: React.FC<{ name: string }> = ({ name }) => {
    const queryClient = useQueryClient();
    const [open, setOpen] = useState(false);
    const save = useMutation({
        mutationFn: ({ schedule, cron }: { schedule: string; cron: string }) =>
            createScheduledJob({ name: schedule, cron_expression: cron, pipeline: name }),
        onSuccess: (job) => {
            queryClient.invalidateQueries({ queryKey: ['scheduled-jobs'] });
            toaster.create({ title: 'Scheduled', description: `${job.name} starts ${name}`, type: 'success', duration: 4000 });
            setOpen(false);
        },
        onError: (error: ApiError) => {
            toaster.create({ title: 'Failed to schedule the pipeline', description: error.message, type: 'error', duration: 8000 });
        },
    });
    return (
        <>
            <Tooltip content="Start this pipeline on a cron schedule">
                <Button
                    size="sm"
                    variant="outline"
                    borderColor="var(--color-border)"
                    color="var(--color-text)"
                    _hover={{ bg: 'var(--color-bg-hover)' }}
                    onClick={() => setOpen(true)}
                >
                    <LuCalendar /> Schedule
                </Button>
            </Tooltip>
            {open && (
                <ScheduleDialog
                    title="Schedule this pipeline"
                    note="Each time, starts a run of the saved pipeline as it is then: its steps keep their own scripts and profiles."
                    baseName={name}
                    onClose={() => setOpen(false)}
                    onSave={(schedule, cron) => save.mutate({ schedule, cron })}
                    isSaving={save.isPending}
                />
            )}
        </>
    );
};

// the list shows the pipelines run most recently, the search finds the others
const PIPELINES_SHOWN = 25;

/** The clusters of the steps of a definition ("<cluster>/<profile>"): for the pipelines never run */
const definitionClusters = (node?: PipelineNode, out: string[] = []): string[] => {
    if (!node) return out;
    if (node.type === 'job') {
        const cluster = node.cluster || (node.profile || '').split('/')[0];
        if (cluster && !out.includes(cluster)) out.push(cluster);
        return out;
    }
    for (const child of node.jobs || []) definitionClusters(child, out);
    return out;
};

/** /pipelines: the saved pipelines, most recently run first */
export const PipelinesView: React.FC = () => {
    usePageTitle('Pipelines');
    const paths = useBujangPaths();
    const navigate = useNavigate();
    const [isCreateOpen, setIsCreateOpen] = useState(false);
    const [search, setSearch] = useState('');

    const { data: names = [], isLoading, error } = useQuery<string[], ApiError>({
        queryKey: ['pipeline-template-files'],
        queryFn: getPipelineTemplatesList,
    });
    const definitions = useQueries({
        queries: names.map((name) => ({
            queryKey: ['pipeline-definition', name],
            queryFn: async () => (await loadPipelineFromFile(name)) as PipelineTemplateFileData,
            retry: false,
        })),
    });
    const { data: runs = [] } = usePipelineRuns();

    const rows = names.map((name, index) => {
        const data = definitions[index]?.data;
        const own = runsOf(runs, name, data?.name);
        return { name, data, last: own[0] as PipelineRunSummary | undefined, count: own.length };
    });
    // most recently run first, then the ones never run by name
    rows.sort((a, b) => (b.last?.started ?? -1) - (a.last?.started ?? -1) || a.name.localeCompare(b.name));
    const needle = search.trim().toLowerCase();
    const matching = needle
        ? rows.filter((row) => row.name.toLowerCase().includes(needle) || (row.data?.description || '').toLowerCase().includes(needle))
        : rows;
    const shown = matching.slice(0, PIPELINES_SHOWN);
    const states = useLiveRunStates(shown.map((row) => row.last).filter(Boolean) as PipelineRunSummary[]);

    return (
        <Box p={6} bg="var(--color-bg-page)" minH="100vh">
            <VStack gap={6} align="stretch">
                <Flex align="center" flexWrap="wrap" gap={4}>
                    <Heading size="lg" color="var(--color-text)">Pipelines</Heading>
                    <Spacer />
                    <Button
                        onClick={() => setIsCreateOpen(true)}
                        bg="var(--color-primary)"
                        color="var(--color-primary-text)"
                        _hover={{ bg: 'var(--color-primary-hover)' }}
                        fontWeight="medium"
                    >
                        <LuPlus /> New Pipeline
                    </Button>
                </Flex>
                <Text color="var(--color-text-muted)">
                    Several jobs with dependencies, submitted together. Open one to see its graph and its runs.
                </Text>

                {error && (
                    <Alert.Root status="error">
                        <Alert.Indicator />
                        <Alert.Content><Alert.Description>Failed to list the pipelines: {error.message}</Alert.Description></Alert.Content>
                    </Alert.Root>
                )}
                {!isLoading && !error && names.length === 0 && (
                    <Alert.Root status="info">
                        <Alert.Indicator />
                        <Alert.Content>
                            <Alert.Description>No pipeline yet: create one with New Pipeline.</Alert.Description>
                        </Alert.Content>
                    </Alert.Root>
                )}

                {names.length > 0 && (
                    <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm">
                        <Card.Body>
                            <VStack align="stretch" gap={3}>
                                <HStack gap={3} flexWrap="wrap">
                                    <InputGroup startElement={<LuSearch />} maxW="360px">
                                        <Input
                                            size="sm"
                                            placeholder="Search the pipelines"
                                            value={search}
                                            onChange={(e) => setSearch(e.target.value)}
                                            bg="var(--color-input-bg)"
                                            borderColor="var(--color-input-border)"
                                            color="var(--color-text)"
                                        />
                                    </InputGroup>
                                    <Spacer />
                                    <Text fontSize="xs" color="var(--color-text-muted)">
                                        {matching.length > shown.length
                                            ? `${shown.length} of ${matching.length} shown, most recently run first: search to find the others`
                                            : `${matching.length} ${matching.length === 1 ? 'pipeline' : 'pipelines'}, most recently run first`}
                                    </Text>
                                </HStack>
                                {shown.length === 0 ? (
                                    <Text fontSize="sm" color="var(--color-text-muted)">No pipeline matches {search}.</Text>
                                ) : (
                                    <Table.Root size="sm" variant="outline" css={COMPACT_ROWS}>
                                        <Table.Header>
                                            <Table.Row>
                                                <Table.ColumnHeader>Name</Table.ColumnHeader>
                                                <Table.ColumnHeader textAlign="end" px={4}>Steps</Table.ColumnHeader>
                                                <Table.ColumnHeader textAlign="end" px={4}>Runs</Table.ColumnHeader>
                                                <Table.ColumnHeader px={4}>Cluster</Table.ColumnHeader>
                                                <Table.ColumnHeader px={4}>Status</Table.ColumnHeader>
                                                <Table.ColumnHeader px={4}>Last run</Table.ColumnHeader>
                                                <Table.ColumnHeader px={4}>Description</Table.ColumnHeader>
                                                <Table.ColumnHeader />
                                            </Table.Row>
                                        </Table.Header>
                                        <Table.Body>
                                            {shown.map(({ name, data, last, count }) => {
                                                const clusters = last?.clusters?.length ? last.clusters : definitionClusters(data?.definition);
                                                return (
                                                <Table.Row
                                                    key={name}
                                                    cursor="pointer"
                                                    onClick={() => navigate(paths.pipelineDetails(name))}
                                                    _hover={{ bg: 'var(--color-bg-hover)' }}
                                                >
                                                    <Table.Cell fontWeight="semibold">
                                                        <Link asChild color="var(--color-text)">
                                                            <RouterLink to={paths.pipelineDetails(name)} onClick={(e) => e.stopPropagation()}>
                                                                <ClipText text={name} maxW={CLIP.name} />
                                                            </RouterLink>
                                                        </Link>
                                                    </Table.Cell>
                                                    <Table.Cell textAlign="end" px={4}>
                                                        {data?.definition ? countSteps(data.definition) : '-'}
                                                    </Table.Cell>
                                                    <Table.Cell textAlign="end" px={4}>
                                                        {count || <Text as="span" color="var(--color-text-muted)">0</Text>}
                                                    </Table.Cell>
                                                    <Table.Cell px={4} fontSize="xs" fontFamily="mono">
                                                        {/* 12 characters at most, the full list in the tooltip */}
                                                        <Tooltip content={clusters.join(', ')} disabled={clusters.join(', ').length <= 12}>
                                                            <Text truncate maxW="12ch">{clusters.length ? clusters.join(', ') : '-'}</Text>
                                                        </Tooltip>
                                                    </Table.Cell>
                                                    <Table.Cell px={4} whiteSpace="nowrap">
                                                        {last ? (
                                                            <Badge colorPalette={runStateColor(last.status, states[last.run_id] ?? undefined)}>
                                                                {runLabel(last, states[last.run_id])}
                                                            </Badge>
                                                        ) : <Text fontSize="xs" color="var(--color-text-muted)">-</Text>}
                                                    </Table.Cell>
                                                    <Table.Cell px={4} fontSize="xs" whiteSpace="nowrap">
                                                        {last ? (
                                                            <Tooltip content={formatStarted(last.started)}>
                                                                <Text>{formatAgo(last.started)}</Text>
                                                            </Tooltip>
                                                        ) : <Text color="var(--color-text-muted)">never</Text>}
                                                    </Table.Cell>
                                                    <Table.Cell px={4} fontSize="xs" color="var(--color-text-muted)" maxW="520px">
                                                        <Text lineClamp={2}>{data?.description || '-'}</Text>
                                                    </Table.Cell>
                                                    <Table.Cell textAlign="end">
                                                        <RunButton name={name} size="xs" onStarted={(run) => navigate(paths.pipelineDetails(name, run.run_id))} />
                                                    </Table.Cell>
                                                </Table.Row>
                                                );
                                            })}
                                        </Table.Body>
                                    </Table.Root>
                                )}
                            </VStack>
                        </Card.Body>
                    </Card.Root>
                )}
            </VStack>

            {/* mounted while open: the form starts from the pipeline every time */}
            {isCreateOpen && (
                <PipelineEditor
                    isOpen
                    onClose={() => setIsCreateOpen(false)}
                    onSaved={(name) => navigate(paths.pipelineDetails(name))}
                />
            )}
        </Box>
    );
};

/** /pipelines/:pipelineName: the graph of a pipeline, Run, the run shown (?run=, else the latest) and its runs */
export const PipelineDetailsView: React.FC = () => {
    const { pipelineName = '' } = useParams();
    usePageTitle(pipelineName ? `Pipeline ${pipelineName}` : 'Pipeline');
    const paths = useBujangPaths();
    const navigate = useNavigate();
    const [params, setParams] = useSearchParams();
    const [isEditOpen, setIsEditOpen] = useState(false);

    const { data: pipeline, error } = usePipelineDefinition(pipelineName);
    const { data: allRuns = [] } = usePipelineRuns();
    const runs = runsOf(allRuns, pipelineName, pipeline?.name);
    const shownRunId = params.get('run') ?? runs[0]?.run_id ?? null;

    // shares the cache (and the polling) of PipelineRunProgress
    const { data: shownRun } = useQuery<PipelineRunStatus, ApiError>({
        queryKey: ['pipeline-run', shownRunId],
        queryFn: () => getPipelineRunStatus(shownRunId as string),
        enabled: !!shownRunId,
    });
    const selectRun = (runId: string) => setParams({ run: runId });
    const runStates = useLiveRunStates(runs);

    return (
        <Box p={6} bg="var(--color-bg-page)" minH="100vh">
            <VStack gap={6} align="stretch">
                <Link asChild fontSize="sm" color="var(--color-text-muted)" w="fit-content">
                    <RouterLink to={paths.pipelines()}><LuArrowLeft /> Pipelines</RouterLink>
                </Link>
                <Flex align="center" flexWrap="wrap" gap={4}>
                    <Heading size="lg" color="var(--color-text)">{pipelineName}</Heading>
                    <Spacer />
                    {pipeline && (
                        <>
                            <Button
                                variant="outline"
                                size="sm"
                                onClick={() => setIsEditOpen(true)}
                                borderColor="var(--color-border)"
                                color="var(--color-text)"
                                _hover={{ bg: 'var(--color-bg-hover)' }}
                            >
                                <LuPencil /> Edit
                            </Button>
                            <ScheduleButton name={pipelineName} />
                            <RunButton name={pipelineName} onStarted={(run) => selectRun(run.run_id)} />
                        </>
                    )}
                </Flex>
                {pipeline?.description && <Text color="var(--color-text-muted)" whiteSpace="pre-wrap">{pipeline.description}</Text>}

                {error && (
                    <Alert.Root status={error.status === 404 ? 'warning' : 'error'}>
                        <Alert.Indicator />
                        <Alert.Content>
                            <Alert.Description>
                                {error.status === 404
                                    ? `No saved pipeline named ${pipelineName}${runs.length ? ': its runs are on the left' : ''}.`
                                    : `Failed to load the pipeline: ${error.message}`}
                            </Alert.Description>
                        </Alert.Content>
                    </Alert.Root>
                )}

                {/* the runs on the left choose what the rest of the page shows */}
                <Flex gap={6} align={{ base: 'stretch', lg: 'flex-start' }} direction={{ base: 'column', lg: 'row' }}>
                    <Card.Root
                        bg="var(--color-bg-card)"
                        borderColor="var(--color-border)"
                        borderRadius="lg"
                        boxShadow="sm"
                        w={{ base: '100%', lg: '280px' }}
                        flexShrink={0}
                        position={{ lg: 'sticky' }}
                        top={4}
                        overflow="hidden"
                    >
                        <Card.Header py={3} borderBottom="1px solid" borderColor="var(--color-border)">
                            <HStack>
                                <Heading size="sm" color="var(--color-text)">Runs</Heading>
                                <Spacer />
                                <Text fontSize="xs" color="var(--color-text-muted)">{runs.length}</Text>
                            </HStack>
                        </Card.Header>
                        <Card.Body p={0} maxH={{ lg: 'calc(100vh - 140px)' }} overflowY="auto">
                            {runs.length === 0 ? (
                                <Text p={4} fontSize="sm" color="var(--color-text-muted)">No run yet: use Run.</Text>
                            ) : (
                                <VStack gap={0} align="stretch">
                                    {runs.map((run) => {
                                        const selected = run.run_id === shownRunId;
                                        const state = selected && shownRun?.state && shownRun.state !== 'unknown' ? shownRun.state : runStates[run.run_id];
                                        return (
                                            <Box
                                                key={run.run_id}
                                                as="button"
                                                textAlign="start"
                                                px={4}
                                                py={2}
                                                cursor="pointer"
                                                onClick={() => selectRun(run.run_id)}
                                                bg={selected ? 'var(--color-bg-hover)' : undefined}
                                                _hover={{ bg: 'var(--color-bg-hover)' }}
                                                borderLeft="3px solid"
                                                borderLeftColor={selected ? 'var(--color-primary)' : 'transparent'}
                                                borderBottom="1px solid"
                                                borderBottomColor="var(--color-border)"
                                                aria-current={selected ? 'true' : undefined}
                                            >
                                                <HStack gap={2}>
                                                    <Badge size="sm" colorPalette={runStateColor(run.status, state ?? undefined)}>{runLabel(run, state)}</Badge>
                                                    <AgentBadge tag={run.agent} />
                                                    <Spacer />
                                                    <Text fontSize="xs" color="var(--color-text-muted)" title={formatStarted(run.started)}>
                                                        {formatAgo(run.started)}
                                                    </Text>
                                                </HStack>
                                                <Text mt={1} fontFamily="mono" fontSize="xs" color="var(--color-text)" truncate>{run.run_id}</Text>
                                                {run.error && <Text fontSize="xs" color="var(--color-text-muted)" lineClamp={2}>{run.error}</Text>}
                                            </Box>
                                        );
                                    })}
                                </VStack>
                            )}
                        </Card.Body>
                    </Card.Root>

                    <VStack gap={6} align="stretch" flex={1} minW={0}>
                        {shownRunId && (
                            <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm">
                                <Card.Body>
                                    <PipelineRunProgress key={shownRunId} runId={shownRunId} />
                                </Card.Body>
                            </Card.Root>
                        )}
                        {/* never run: the steps it would submit */}
                        {!shownRunId && pipeline?.definition && (
                            <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm">
                                <Card.Header pb={0}>
                                    <Heading size="md" color="var(--color-text)">Steps</Heading>
                                </Card.Header>
                                <Card.Body>
                                    <Table.Root size="sm" variant="outline" css={COMPACT_ROWS}>
                                        <Table.Header>
                                            <Table.Row>
                                                <Table.ColumnHeader>Step</Table.ColumnHeader>
                                                <Table.ColumnHeader>Profile</Table.ColumnHeader>
                                            </Table.Row>
                                        </Table.Header>
                                        <Table.Body>
                                            {stepRows(pipeline.definition, []).map((row, index) => {
                                                const node = row.node;
                                                return (
                                                    <Table.Row key={index} bg={row.kind === 'group' ? 'var(--color-bg-page)' : undefined}>
                                                        <Table.Cell pl={`${12 + row.depth * 20}px`} whiteSpace="nowrap" fontSize={row.kind === 'group' ? 'sm' : 'xs'} fontFamily={row.kind === 'group' ? undefined : 'mono'}>
                                                            <Text as="span" display="inline-block" minW="1.6em" color="var(--color-text-muted)" fontFamily="mono" fontSize="xs">{row.marker}</Text>
                                                            {node?.type === 'job'
                                                                ? <ClipText as="span" display="inline-block" verticalAlign="bottom" text={node.label || node.script} maxW={CLIP.name} />
                                                                : <><Badge size="sm" variant="outline" mr={2} textTransform="capitalize">{node?.type}</Badge><ClipText as="span" display="inline-block" verticalAlign="bottom" fontWeight="semibold" text={node?.name} maxW={CLIP.name} /></>}
                                                        </Table.Cell>
                                                        <Table.Cell fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">
                                                            {node?.type === 'job' ? <ClipText text={node.profile} maxW={CLIP.id} /> : `${countJobs(node!)} steps`}
                                                        </Table.Cell>
                                                    </Table.Row>
                                                );
                                            })}
                                        </Table.Body>
                                    </Table.Root>
                                </Card.Body>
                            </Card.Root>
                        )}
                    </VStack>
                </Flex>
            </VStack>

            {isEditOpen && (
                <PipelineEditor
                    isOpen
                    onClose={() => setIsEditOpen(false)}
                    loaded={pipeline}
                    onSaved={(name) => { if (name !== pipelineName) navigate(paths.pipelineDetails(name)); }}
                />
            )}
        </Box>
    );
};
