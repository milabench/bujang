import React, { useState, useMemo } from 'react';
import { Tooltip } from '../components/tooltip'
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
    Link
} from '@chakra-ui/react';
import { Link as RouterLink, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useBujangPaths } from '../context';
import { NO_JOB_ID } from '../constants';
import { toaster } from '../toast';
import { LuArrowLeft, LuPencil, LuPlay, LuPlus } from 'react-icons/lu';
import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    getSlurmProfiles,
    getSlurmTemplates,
    getPipelineTemplatesList,
    savePipelineToFile,
    loadPipelineFromFile,
    runPipelineTemplate,
    getPipelineRuns,
    getPipelineRunStatus
} from '../api';
import type {
    PipelineNode,
    ApiError,
    PipelineRunResponse,
    PipelineRunSummary,
    PipelineRunStatus
} from '../types';
import { PipelineGraph, graphIsDrawable } from './PipelineGraph';
import { PipelineBuilder } from './PipelineEditor';
import type { PipelineTemplateFileData } from './PipelineEditor';
import { usePageTitle } from '../hooks/usePageTitle';

// Step states: sacct/squeue states for slurm steps (HELD = waiting on an ssh step),
// runner states for ssh steps (data mover)
const stepStateColor = (state?: string): string => {
    switch (state) {
        case 'COMPLETED': return 'green';
        case 'RUNNING': case 'COMPLETING': case 'CONFIGURING': return 'blue';
        case 'PENDING': case 'HELD': case 'STARTING': case 'SUBMITTED': case 'REQUEUED': return 'yellow';
        case 'FAILED': case 'DEPENDENCY_FAILED': case 'TIMEOUT': case 'OUT_OF_MEMORY':
        case 'NODE_FAIL': case 'BOOT_FAIL': case 'DEADLINE': case 'PREEMPTED': return 'red';
        case 'CANCELLED': return 'gray';
        default: return 'gray';
    }
};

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

// Progress of one run: steps with their state and the pipeline log, refreshed until it is over
const PipelineRunProgress: React.FC<{ runId: string }> = ({ runId }) => {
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

    return (
        <VStack align="stretch" gap={4}>
            <HStack gap={3} flexWrap="wrap">
                <Heading size="md" color="var(--color-text)">{run.name || runId}</Heading>
                <Badge colorPalette={runStateColor(run.status, run.state)} size="lg">{label}</Badge>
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
                <Table.Root size="sm" variant="line">
                    <Table.Header bg="var(--color-bg-header)">
                        <Table.Row>
                            <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Step</Table.ColumnHeader>
                            {sweepKeys.length > 0 && (
                                <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)" fontFamily="mono">
                                    {sweepKeys.length === 1 ? sweepKeys[0] : 'Sweep'}
                                </Table.ColumnHeader>
                            )}
                            <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Runs on</Table.ColumnHeader>
                            <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Waits on</Table.ColumnHeader>
                            <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">State</Table.ColumnHeader>
                            <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Job folder</Table.ColumnHeader>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {run.steps.map((step) => (
                            <Table.Row key={step.job_id || step.step} borderColor="var(--color-border)">
                                <Table.Cell fontFamily="mono" fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)">
                                    <JobLogsLink jobId={step.job_id} slurmJobId={step.executor === 'ssh' ? null : step.slurm_jobid}>{step.step}</JobLogsLink>
                                </Table.Cell>
                                {sweepKeys.length > 0 && (
                                    <Table.Cell fontFamily="mono" fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)">
                                        {step.sweep
                                            ? <>{step.sweep}{sweepKeys.length > 1 && <Text as="span" color="var(--color-text-muted)"> ({step.sweep_key})</Text>}</>
                                            : <Text as="span" color="var(--color-text-muted)">-</Text>}
                                    </Table.Cell>
                                )}
                                <Table.Cell fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)">
                                    {step.executor === 'ssh' ? `ssh ${step.host}` : `slurm ${step.slurm_jobid ?? '-'}`}
                                    <Text as="span" color="var(--color-text-muted)"> ({step.profile})</Text>
                                </Table.Cell>
                                <Table.Cell fontFamily="mono" fontSize="sm" color="var(--color-text-muted)" borderColor="var(--color-border)">
                                    {step.after && step.after.length > 0 ? step.after.join(', ') : '-'}
                                </Table.Cell>
                                <Table.Cell borderColor="var(--color-border)">
                                    <Badge colorPalette={stepStateColor(step.state)}>{step.state || 'UNKNOWN'}</Badge>
                                </Table.Cell>
                                <Table.Cell fontFamily="mono" fontSize="xs" color="var(--color-text-muted)" borderColor="var(--color-border)">
                                    <JobLogsLink jobId={step.job_id} slurmJobId={step.executor === 'ssh' ? null : step.slurm_jobid}>{step.job_id}</JobLogsLink>
                                </Table.Cell>
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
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
        mutationFn: runPipelineTemplate,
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

/** /pipelines: the saved pipelines */
export const PipelinesView: React.FC = () => {
    usePageTitle('Pipelines');
    const paths = useBujangPaths();
    const navigate = useNavigate();
    const [isCreateOpen, setIsCreateOpen] = useState(false);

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
                        <Card.Body p={0}>
                            <Table.Root>
                                <Table.Header bg="var(--color-bg-header)">
                                    <Table.Row>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)" pl={4}>Name</Table.ColumnHeader>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Description</Table.ColumnHeader>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Steps</Table.ColumnHeader>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Last run</Table.ColumnHeader>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)" pr={4} />
                                    </Table.Row>
                                </Table.Header>
                                <Table.Body>
                                    {names.map((name, index) => {
                                        const data = definitions[index]?.data;
                                        const last = runsOf(runs, name, data?.name)[0];
                                        return (
                                            <Table.Row
                                                key={name}
                                                cursor="pointer"
                                                onClick={() => navigate(paths.pipelineDetails(name))}
                                                _hover={{ bg: 'var(--color-bg-hover)' }}
                                                borderColor="var(--color-border)"
                                            >
                                                <Table.Cell fontWeight="medium" borderColor="var(--color-border)" pl={4} py={3}>
                                                    <Link asChild color="var(--color-text)" fontWeight="semibold">
                                                        <RouterLink to={paths.pipelineDetails(name)} onClick={(e) => e.stopPropagation()}>{name}</RouterLink>
                                                    </Link>
                                                </Table.Cell>
                                                <Table.Cell fontSize="sm" color="var(--color-text-muted)" borderColor="var(--color-border)" maxW="520px">
                                                    <Text lineClamp={2}>{data?.description || '-'}</Text>
                                                </Table.Cell>
                                                <Table.Cell fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)">
                                                    {data?.definition ? countSteps(data.definition) : '-'}
                                                </Table.Cell>
                                                <Table.Cell fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)" whiteSpace="nowrap">
                                                    {last ? (
                                                        <HStack gap={2}>
                                                            <Text>{formatStarted(last.started)}</Text>
                                                            {last.status !== 'submitted' && <Badge colorPalette={runStateColor(last.status)}>{last.status}</Badge>}
                                                        </HStack>
                                                    ) : <Text color="var(--color-text-muted)">never</Text>}
                                                </Table.Cell>
                                                <Table.Cell borderColor="var(--color-border)" pr={4} textAlign="end">
                                                    <RunButton name={name} size="xs" onStarted={(run) => navigate(paths.pipelineDetails(name, run.run_id))} />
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

    const { data: pipeline, error, isLoading } = usePipelineDefinition(pipelineName);
    const { data: allRuns = [] } = usePipelineRuns();
    const runs = runsOf(allRuns, pipelineName, pipeline?.name);
    const shownRunId = params.get('run') ?? runs[0]?.run_id ?? null;

    // shares the cache (and the polling) of PipelineRunProgress
    const { data: shownRun } = useQuery<PipelineRunStatus, ApiError>({
        queryKey: ['pipeline-run', shownRunId],
        queryFn: () => getPipelineRunStatus(shownRunId as string),
        enabled: !!shownRunId,
    });
    const states = useMemo(() => {
        const out: Record<string, string> = {};
        for (const step of shownRun?.steps ?? []) if (step.step && step.state) out[step.step] = step.state;
        return out;
    }, [shownRun]);

    // the graph of the run shown is the definition it was started with (the pipeline may have changed since)
    const graphDefinition = shownRun?.definition ?? pipeline?.definition;

    const selectRun = (runId: string) => setParams({ run: runId });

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
                                    ? `No saved pipeline named ${pipelineName}${runs.length ? ': its runs are below' : ''}.`
                                    : `Failed to load the pipeline: ${error.message}`}
                            </Alert.Description>
                        </Alert.Content>
                    </Alert.Root>
                )}

                {(graphDefinition ? graphIsDrawable(graphDefinition) : isLoading) && (
                    <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm">
                        <Card.Header pb={0}>
                            <HStack>
                                <Heading size="md" color="var(--color-text)">Graph</Heading>
                                <Spacer />
                                {shownRunId && Object.keys(states).length > 0 && (
                                    <Text fontSize="xs" color="var(--color-text-muted)">
                                        {shownRun?.definition ? 'definition and step states' : 'step states'} of run {shownRunId}
                                    </Text>
                                )}
                            </HStack>
                        </Card.Header>
                        <Card.Body>
                            {graphDefinition
                                ? <PipelineGraph definition={graphDefinition} states={states} />
                                : <Text color="var(--color-text-muted)">Loading...</Text>}
                        </Card.Body>
                    </Card.Root>
                )}

                {shownRunId && (
                    <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm">
                        <Card.Body>
                            <PipelineRunProgress key={shownRunId} runId={shownRunId} />
                        </Card.Body>
                    </Card.Root>
                )}

                <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm">
                    <Card.Header borderBottom="1px" borderColor="var(--color-border)">
                        <Heading size="md" color="var(--color-text)">Runs</Heading>
                    </Card.Header>
                    <Card.Body pt={4}>
                        {runs.length === 0 ? (
                            <Text color="var(--color-text-muted)">No run yet: use Run.</Text>
                        ) : (
                            <Table.Root size="sm" variant="line">
                                <Table.Header bg="var(--color-bg-header)">
                                    <Table.Row>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Run</Table.ColumnHeader>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Started</Table.ColumnHeader>
                                        <Table.ColumnHeader color="var(--color-text)" borderColor="var(--color-border)">Submission</Table.ColumnHeader>
                                    </Table.Row>
                                </Table.Header>
                                <Table.Body>
                                    {runs.map((run) => (
                                        <Table.Row
                                            key={run.run_id}
                                            cursor="pointer"
                                            onClick={() => selectRun(run.run_id)}
                                            bg={run.run_id === shownRunId ? 'var(--color-bg-hover)' : undefined}
                                            _hover={{ bg: 'var(--color-bg-hover)' }}
                                            borderColor="var(--color-border)"
                                        >
                                            <Table.Cell fontFamily="mono" fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)">
                                                {run.run_id}
                                                {run.run_id === shownRunId && <Badge ml={2} size="sm" variant="outline">shown</Badge>}
                                            </Table.Cell>
                                            <Table.Cell fontSize="sm" color="var(--color-text)" borderColor="var(--color-border)">{formatStarted(run.started)}</Table.Cell>
                                            <Table.Cell borderColor="var(--color-border)">
                                                <Badge colorPalette={runStateColor(run.status)}>{run.status}</Badge>
                                                {run.error && <Text as="span" fontSize="xs" color="var(--color-text-muted)" ml={2}>{run.error}</Text>}
                                            </Table.Cell>
                                        </Table.Row>
                                    ))}
                                </Table.Body>
                            </Table.Root>
                        )}
                    </Card.Body>
                </Card.Root>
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
