import React, { useEffect, useMemo, useState } from 'react';
import { Badge, Box, Button, Code, Grid, HStack, Heading, Link, NativeSelect, Spinner, Table, Text, VStack } from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link as RouterLink, useLocation, useNavigate } from 'react-router-dom';
import {
    LuArrowLeft,
    LuArrowRight,
    LuBot,
    LuBrush,
    LuCalendarClock,
    LuCheck,
    LuFlag,
    LuFolder,
    LuKeyRound,
    LuList,
    LuPlug,
    LuRocket,
    LuSend,
    LuTerminal,
    LuWorkflow,
} from 'react-icons/lu';
import {
    getAgentSessions,
    getSettings,
    getSlurmClusters,
    getSlurmJobStderrFull,
    getSlurmJobStderrSize,
    getSlurmJobStdoutFull,
    getSlurmJobStdoutSize,
    getSlurmJobStatusSimple,
    getSlurmPersistedJobs,
    getSlurmProfiles,
    getSlurmTemplateContent,
    getSshConnections,
    getSshSettings,
    submitSlurmJob,
} from '../api';
import type { SlurmCluster } from '../api';
import type { AgentSession, ApiError, PersitedJobInfo, SettingsInfo, SlurmJobSubmitResponse, SshConnections, SshSettings } from '../types';
import { LinkableCard, Steps } from '../components/LinkableCard';
import { MasterBadge, SSH_CONNECTIONS_KEY, SshConnectDialog, isConnected, useSshConnectGate } from '../components/SshConnectDialog';
import { McpHelp } from './AgentActivityView';
import { LogDisplay } from './LogDisplay';
import { FoldersCard, SecretsCard, SETTINGS_KEY, SshCard } from './SettingsView';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';
import { toaster } from '../toast';

const errorMessage = (error: unknown) => (error as ApiError)?.message || String(error);

const inputStyle = {
    bg: 'var(--color-input-bg)',
    borderColor: 'var(--color-input-border)',
    color: 'var(--color-text)',
} as const;

/** The steps the user went past with Next (the steps bujang cannot check by itself) */
const SEEN_KEY = 'bujang-setup-seen';

function loadSeen(): string[] {
    try {
        const parsed = JSON.parse(localStorage.getItem(SEEN_KEY) || '[]');
        return Array.isArray(parsed) ? parsed : [];
    } catch {
        return [];
    }
}

function saveSeen(seen: string[]): void {
    try {
        localStorage.setItem(SEEN_KEY, JSON.stringify(seen));
    } catch {
        // storage unavailable: the checkmarks last for this page only
    }
}

type StepId = 'welcome' | 'folders' | 'ssh' | 'connect' | 'first-job' | 'secrets' | 'mcp' | 'next';

interface StepDef {
    id: StepId;
    label: string;
    icon: React.ReactNode;
    optional?: boolean;
}

/** The steps, in order; their ids are the URL hashes (/setup#ssh) and match the Settings card ids */
const STEPS: StepDef[] = [
    { id: 'welcome', label: 'Welcome', icon: <LuRocket /> },
    { id: 'folders', label: 'Folders', icon: <LuFolder /> },
    { id: 'ssh', label: 'SSH config', icon: <LuTerminal /> },
    { id: 'connect', label: 'Connect', icon: <LuPlug /> },
    { id: 'first-job', label: 'First job', icon: <LuSend /> },
    { id: 'secrets', label: 'Secrets', icon: <LuKeyRound />, optional: true },
    { id: 'mcp', label: 'Agents (MCP)', icon: <LuBot />, optional: true },
    { id: 'next', label: 'Next steps', icon: <LuFlag /> },
];

const isStep = (id: string): id is StepId => STEPS.some(s => s.id === id);

// ─── Steps without a Settings card ──────────────────────────────────

const WelcomeStep: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const g = info.general;
    return (
        <LinkableCard id="welcome" icon={<LuRocket />} title="Welcome to bujang">
            <Text fontSize="sm" color="var(--color-text)">
                bujang submits your jobs to Slurm clusters over ssh, keeps a copy of each job folder on this
                machine (logs, outputs) and lets agents run jobs through its MCP endpoint. This guide walks
                through the setup, one step at a time; each step can be skipped and done later from Settings.
            </Text>
            <Steps
                steps={[
                    { title: 'Folders', body: 'where the jobs are kept, here and on the clusters' },
                    { title: 'SSH config', body: 'the ssh entries of the clusters, written into your ssh config' },
                    { title: 'Connect', body: 'log in once (two-factor prompts included): bujang reuses the connection' },
                    { title: 'First job', body: 'submit a hello world job and watch it come back' },
                    { title: 'Secrets and agents (optional)', body: 'values for your scripts, an agent connected over MCP' },
                ]}
            />
            <Box fontSize="sm" color="var(--color-text-muted)">
                {g.clusters.length > 0 ? (
                    <>Clusters configured: {g.clusters.map(c => <Badge key={c} mr={1} variant="subtle">{c}</Badge>)}</>
                ) : (
                    <>No cluster is configured yet: a plugin or <Code fontSize="xs">bujang init</Code> adds them.</>
                )}
            </Box>
            {!info.writable && (
                <Text fontSize="sm" color="var(--color-status-pending)">
                    This server is read-only ({info.read_only_reason || 'settings cannot be edited here'}): the steps show
                    what is set, the changes go through <Code fontSize="xs">bujang init</Code> / <Code fontSize="xs">bujang ssh</Code>.
                </Text>
            )}
        </LinkableCard>
    );
};

const ConnectStep: React.FC<{ connections?: SshConnections; isLoading: boolean }> = ({ connections, isLoading }) => {
    const [cluster, setCluster] = useState<string | null>(null);
    const [open, setOpen] = useState(false);
    const queryClient = useQueryClient();
    const logins = (connections?.hosts || []).filter(h => h.login_node);

    const connect = (name: string | null) => { setCluster(name); setOpen(true); };

    return (
        <LinkableCard
            id="connect"
            icon={<LuPlug />}
            title="Connect to the clusters"
            subtitle="bujang opens one shared ssh connection per cluster (ControlMaster) and runs every ssh, rsync and squeue through it."
        >
            <Steps
                steps={[
                    { title: 'Connect', body: 'Click Connect next to a cluster: ssh starts on the server.' },
                    {
                        title: 'Answer the prompts',
                        body: 'A two-factor passcode, a password or a new host key: they show up in the dialog, answer them there.',
                    },
                    { title: 'Done', body: 'The connection stays open: the jobs of that cluster sync without asking again.' },
                ]}
            />
            {isLoading && <Spinner />}
            {connections && !connections.writable && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    {connections.read_only_reason || 'Logins cannot be started from this server'}: run{' '}
                    <Code fontSize="xs">ssh &lt;host&gt;</Code> once in a terminal instead.
                </Text>
            )}
            {connections && logins.length === 0 && (
                <Text fontSize="sm" color="var(--color-text-muted)">No cluster to connect to (only local clusters).</Text>
            )}
            {logins.length > 0 && (
                <Table.Root size="sm" variant="outline">
                    <Table.Header>
                        <Table.Row>
                            <Table.ColumnHeader>Cluster</Table.ColumnHeader>
                            <Table.ColumnHeader>Host</Table.ColumnHeader>
                            <Table.ColumnHeader>State</Table.ColumnHeader>
                            <Table.ColumnHeader />
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {logins.map(h => (
                            <Table.Row key={h.host}>
                                <Table.Cell fontWeight="semibold">{h.cluster}</Table.Cell>
                                <Table.Cell fontFamily="mono" fontSize="xs">{h.host}</Table.Cell>
                                <Table.Cell><MasterBadge connection={h} /></Table.Cell>
                                <Table.Cell textAlign="end">
                                    {!isConnected(h) && connections?.writable && (
                                        <Button size="xs" colorPalette="blue" onClick={() => connect(h.cluster)}>
                                            <LuPlug /> Connect
                                        </Button>
                                    )}
                                </Table.Cell>
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
            )}
            <SshConnectDialog
                open={open}
                cluster={cluster}
                purpose="reconnect"
                onClose={() => { setOpen(false); setCluster(null); }}
                onConnected={() => {
                    setOpen(false);
                    setCluster(null);
                    queryClient.invalidateQueries({ queryKey: SSH_CONNECTIONS_KEY });
                }}
            />
        </LinkableCard>
    );
};

const FIRST_TEMPLATE = 'hello_world.sh';
const DONE_STATES = ['COMPLETED', 'FAILED', 'CANCELLED', 'TIMEOUT', 'OUT_OF_MEMORY', 'NODE_FAIL'];
/** How often the logs of the first job are fetched again while it runs (each fetch rsyncs the job folder) */
const FIRST_JOB_LOG_REFRESH = 10000;

const formatFileSize = (bytes: number): string => {
    if (bytes === 0) return '0 B';
    const i = Math.min(3, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${parseFloat((bytes / Math.pow(1024, i)).toFixed(1))} ${['B', 'KB', 'MB', 'GB'][i]}`;
};

const FirstJobStep: React.FC<{ info: SettingsInfo; jobCount?: number }> = ({ info, jobCount }) => {
    const paths = useBujangPaths();
    const queryClient = useQueryClient();
    const [cluster, setCluster] = useState('');
    const [profile, setProfile] = useState('');
    const [submitted, setSubmitted] = useState<SlurmJobSubmitResponse | null>(null);

    const { data: clusters } = useQuery<SlurmCluster[]>({ queryKey: ['slurm-clusters'], queryFn: getSlurmClusters, staleTime: 600000 });
    const { data: profiles } = useQuery({
        queryKey: ['slurm-profiles'],
        queryFn: getSlurmProfiles,
        staleTime: 300000,
        select: (ps) => ps.filter(p => p.executor !== 'ssh'),
    });
    const { data: script, error: scriptError } = useQuery({
        queryKey: ['slurm-template', FIRST_TEMPLATE],
        queryFn: () => getSlurmTemplateContent(FIRST_TEMPLATE),
        staleTime: 600000,
        retry: false,
    });

    useEffect(() => {
        if (!cluster && clusters?.length) {
            setCluster(info.general.default_cluster && clusters.some(c => c.name === info.general.default_cluster)
                ? info.general.default_cluster
                : clusters[0].name);
        }
    }, [clusters, cluster, info.general.default_cluster]);

    // the profiles of this cluster, and those of no cluster in particular
    const choices = useMemo(() => (profiles || []).filter(p => !p.cluster || p.cluster === cluster), [profiles, cluster]);
    useEffect(() => {
        if (profile && !choices.some(p => p.name === profile)) setProfile('');
    }, [choices, profile]);

    const gate = useSshConnectGate();
    const submit = useMutation({
        mutationFn: submitSlurmJob,
        onSuccess: (out) => {
            setSubmitted(out);
            queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
            queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
        },
        onError: (error) => toaster.create({ title: 'Submission failed', description: errorMessage(error), type: 'error', closable: true }),
    });

    const { data: status } = useQuery({
        queryKey: ['setup-first-job', submitted?.jr_job_id, submitted?.job_id],
        queryFn: () => getSlurmJobStatusSimple(submitted!.jr_job_id!, String(submitted!.job_id)),
        enabled: !!submitted?.jr_job_id && !!submitted?.job_id,
        refetchInterval: (q) => (q.state.data && DONE_STATES.some(s => q.state.data!.status.toUpperCase().startsWith(s)) ? false : 5000),
    });
    const finished = !!status && DONE_STATES.some(s => status.status.toUpperCase().startsWith(s));
    const started = !!status && !status.status.toUpperCase().startsWith('PENDING');

    const go = () => {
        const sbatch_args = choices.find(p => p.name === profile)?.sbatch_args || [];
        const request = { script: script || '', job_name: 'hello-world', cluster, sbatch_args };
        gate.ensure(cluster, () => submit.mutate(request));
    };

    const submitPage = `${paths.submitJob()}?${new URLSearchParams({ cluster, template: FIRST_TEMPLATE, ...(profile ? { profile } : {}) })}`;

    return (
        <LinkableCard
            id="first-job"
            icon={<LuSend />}
            title="Submit a first job"
            subtitle={<>The built-in <Code fontSize="xs">{FIRST_TEMPLATE}</Code>: one core for five minutes, writes <Code fontSize="xs">output/hello.txt</Code>.</>}
        >
            <Text fontSize="sm" color="var(--color-text)">
                Pick a cluster and, if it needs an account or a partition, a profile that sets them. bujang uploads the
                script to the cluster, runs <Code fontSize="xs">sbatch</Code>, then brings the job folder back here.
            </Text>
            <HStack gap={3} wrap="wrap" align="end">
                <Box>
                    <Text fontSize="xs" color="var(--color-text-muted)" mb={1}>Cluster</Text>
                    <NativeSelect.Root size="sm" w="200px">
                        <NativeSelect.Field {...inputStyle} value={cluster} onChange={(e) => setCluster(e.target.value)}>
                            {(clusters || []).map(c => <option key={c.name} value={c.name}>{c.name}</option>)}
                        </NativeSelect.Field>
                        <NativeSelect.Indicator />
                    </NativeSelect.Root>
                </Box>
                <Box>
                    <Text fontSize="xs" color="var(--color-text-muted)" mb={1}>Profile</Text>
                    <NativeSelect.Root size="sm" w="240px">
                        <NativeSelect.Field {...inputStyle} value={profile} onChange={(e) => setProfile(e.target.value)}>
                            <option value="">none (the script's #SBATCH lines)</option>
                            {choices.map(p => <option key={p.name} value={p.name}>{p.name}</option>)}
                        </NativeSelect.Field>
                        <NativeSelect.Indicator />
                    </NativeSelect.Root>
                </Box>
                <Button size="sm" colorPalette="blue" disabled={!cluster || !script} loading={submit.isPending} onClick={go}>
                    <LuSend /> Submit
                </Button>
                <Link asChild fontSize="sm" color="var(--color-link, var(--color-primary))">
                    <RouterLink to={submitPage}>or open it in the submit page</RouterLink>
                </Link>
            </HStack>
            {clusters && clusters.length === 0 && (
                <Text fontSize="sm" color="var(--color-status-pending)">
                    No cluster is configured: add one with a plugin or <Code fontSize="xs">bujang init</Code>, then come back.
                </Text>
            )}
            {scriptError && (
                <Text fontSize="sm" color="var(--color-status-failed)">
                    Cannot load {FIRST_TEMPLATE}: {errorMessage(scriptError)}
                </Text>
            )}
            {submitted && (
                <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" p={3}>
                    {submitted.success === false || submitted.error ? (
                        <Text fontSize="sm" color="var(--color-status-failed)">{submitted.error || submitted.message || 'The submission failed.'}</Text>
                    ) : (
                        <HStack gap={3} wrap="wrap" fontSize="sm">
                            <Text color="var(--color-text)">Submitted: Slurm job <Code fontSize="xs">{submitted.job_id}</Code></Text>
                            {status ? <Badge colorPalette={status.status.toUpperCase().startsWith('COMPLETED') ? 'green' : 'blue'}>{status.status}</Badge> : <Spinner size="xs" />}
                            {submitted.jr_job_id && (
                                <Link asChild color="var(--color-link, var(--color-primary))">
                                    <RouterLink to={paths.jobLogs(submitted.job_id || 0, submitted.jr_job_id)}>open the job logs</RouterLink>
                                </Link>
                            )}
                        </HStack>
                    )}
                    {submitted.success !== false && !submitted.error && submitted.jr_job_id && (
                        started ? (
                            <Grid templateColumns={{ base: '1fr', lg: '1fr 1fr' }} gap={3} mt={3}>
                                {(['stdout', 'stderr'] as const).map(kind => (
                                    <Box key={kind} h="280px" display="flex" flexDirection="column">
                                        <LogDisplay
                                            logType={kind}
                                            jrJobId={submitted.jr_job_id!}
                                            isJobFinished={finished}
                                            formatFileSize={formatFileSize}
                                            fetchLogData={kind === 'stdout' ? getSlurmJobStdoutFull : getSlurmJobStderrFull}
                                            getSlurmJobLogSize={kind === 'stdout' ? getSlurmJobStdoutSize : getSlurmJobStderrSize}
                                            refreshInterval={FIRST_JOB_LOG_REFRESH}
                                        />
                                    </Box>
                                ))}
                            </Grid>
                        ) : (
                            <Text fontSize="sm" color="var(--color-text-muted)" mt={2}>
                                The logs show up here once the job starts.
                            </Text>
                        )
                    )}
                </Box>
            )}
            {!submitted && jobCount !== undefined && jobCount > 0 && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    You already have {jobCount} job{jobCount > 1 ? 's' : ''}: this step is done, submit another one if you like.
                </Text>
            )}
            {gate.dialog}
        </LinkableCard>
    );
};

const McpStep: React.FC<{ sessions?: AgentSession[] }> = ({ sessions }) => {
    const paths = useBujangPaths();
    return (
        <LinkableCard
            id="mcp"
            icon={<LuBot />}
            title="Connect an agent (MCP)"
            subtitle="Agents (Claude Code, other MCP clients) list, submit and watch jobs through the MCP endpoint of this server."
        >
            <Steps
                steps={[
                    { title: 'Add the server to your agent', body: 'Run the command below (Claude Code), or give the URL to your MCP client.' },
                    { title: 'Name the agent', body: <>Change <Code fontSize="xs">my-agent</Code>: the name shows on the jobs it submits.</> },
                    { title: 'Ask it something', body: '"list my bujang jobs": its first call shows up below.' },
                ]}
            />
            <McpHelp />
            {sessions && sessions.length > 0 ? (
                <HStack gap={2} fontSize="sm" wrap="wrap">
                    <Badge colorPalette="green">connected</Badge>
                    <Text color="var(--color-text)">
                        {sessions.length} agent session{sessions.length > 1 ? 's' : ''}, last: <b>{sessions[0].agent}</b>.
                    </Text>
                    <Link asChild color="var(--color-link, var(--color-primary))">
                        <RouterLink to={paths.agent()}>Agent Activity</RouterLink>
                    </Link>
                </HStack>
            ) : (
                <HStack gap={2} fontSize="sm" color="var(--color-text-muted)">
                    <Spinner size="xs" />
                    <Text>Waiting for the first call of an agent…</Text>
                </HStack>
            )}
        </LinkableCard>
    );
};

const NextStep: React.FC = () => {
    const paths = useBujangPaths();
    const links: { to: string; icon: React.ReactNode; label: string; body: string }[] = [
        { to: paths.jobs(), icon: <LuList />, label: 'Jobs', body: 'every job, its logs, outputs and state' },
        { to: paths.submitJob(), icon: <LuSend />, label: 'Submit Job', body: 'scripts, profiles, attachments, script arguments' },
        { to: paths.pipelines(), icon: <LuWorkflow />, label: 'Pipelines', body: 'chain jobs: one step uses the outputs of the previous' },
        { to: paths.scheduled(), icon: <LuCalendarClock />, label: 'Scheduled Jobs', body: 'run a script on a cron schedule' },
        { to: paths.janitor(), icon: <LuBrush />, label: 'Janitor', body: 'background syncs, cleanups, the archive' },
    ];
    return (
        <LinkableCard id="next" icon={<LuFlag />} title="You are set up">
            <Text fontSize="sm" color="var(--color-text)">Everything here stays editable in Settings. Where to go from here:</Text>
            <Grid templateColumns={{ base: '1fr', md: 'repeat(2, minmax(0, 1fr))' }} gap={3}>
                {links.map(l => (
                    <RouterLink key={l.label} to={l.to}>
                        <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" p={3} _hover={{ bg: 'var(--color-bg-hover)' }} h="100%">
                            <HStack gap={2} color="var(--color-text)" fontWeight="semibold" fontSize="sm">{l.icon}<Text>{l.label}</Text></HStack>
                            <Text fontSize="xs" color="var(--color-text-muted)" mt={1}>{l.body}</Text>
                        </Box>
                    </RouterLink>
                ))}
            </Grid>
        </LinkableCard>
    );
};

// ─── Step list ──────────────────────────────────────────────────────

const StepList: React.FC<{ current: StepId; done: Record<StepId, boolean>; onSelect: (id: StepId) => void }> = ({ current, done, onSelect }) => (
    <VStack as="ol" align="stretch" gap={1} listStyleType="none" m={0} p={0}>
        {STEPS.map((step, i) => {
            const active = step.id === current;
            return (
                <li key={step.id}>
                    <HStack
                        as="button"
                        w="100%"
                        gap={3}
                        px={3}
                        py={2}
                        borderRadius="md"
                        textAlign="left"
                        bg={active ? 'var(--color-bg-hover)' : 'transparent'}
                        _hover={{ bg: 'var(--color-bg-hover)' }}
                        onClick={() => onSelect(step.id)}
                        aria-current={active ? 'step' : undefined}
                    >
                        <Box
                            flexShrink={0}
                            w="22px"
                            h="22px"
                            borderRadius="full"
                            fontSize="xs"
                            fontWeight="bold"
                            display="flex"
                            alignItems="center"
                            justifyContent="center"
                            bg={done[step.id] ? 'var(--color-status-running)' : active ? 'var(--color-primary)' : 'transparent'}
                            color={done[step.id] || active ? 'white' : 'var(--color-text-muted)'}
                            borderWidth={done[step.id] || active ? 0 : '1px'}
                            borderColor="var(--color-border)"
                        >
                            {done[step.id] ? <LuCheck /> : i + 1}
                        </Box>
                        <Box minW={0}>
                            <Text fontSize="sm" fontWeight={active ? 'semibold' : 'normal'} color={active ? 'var(--color-primary)' : 'var(--color-text)'} truncate>
                                {step.label}
                            </Text>
                            {step.optional && <Text fontSize="2xs" color="var(--color-text-muted)">optional</Text>}
                        </Box>
                    </HStack>
                </li>
            );
        })}
    </VStack>
);

// ─── Page ───────────────────────────────────────────────────────────

/**
 * First-time setup, one step at a time: folders, the ssh config of the clusters, a login, a first job,
 * secrets, an agent over MCP. Each step reuses the Settings card of the same id; the step list checks
 * what bujang can see by itself (ssh entries installed, a connection open, a job, an agent session).
 */
export const SetupView: React.FC = () => {
    usePageTitle('Setup');
    const location = useLocation();
    const navigate = useNavigate();
    const hash = decodeURIComponent(location.hash.slice(1));
    const current: StepId = isStep(hash) ? hash : 'welcome';
    const index = STEPS.findIndex(s => s.id === current);
    const [seen, setSeen] = useState<string[]>(loadSeen);

    const { data: info, isLoading, error } = useQuery<SettingsInfo>({ queryKey: SETTINGS_KEY, queryFn: getSettings });
    // same key as the SSH card with the default file: installing there updates the checkmark here
    const { data: ssh } = useQuery<SshSettings>({ queryKey: ['bujang-settings-ssh', ''], queryFn: () => getSshSettings(undefined) });
    const { data: connections, isLoading: connectionsLoading } = useQuery<SshConnections>({
        queryKey: SSH_CONNECTIONS_KEY,
        queryFn: () => getSshConnections(),
        refetchInterval: current === 'connect' ? 10000 : 60000,
        refetchOnWindowFocus: false,
        retry: false,
    });
    const { data: jobs } = useQuery<PersitedJobInfo[]>({
        queryKey: ['slurm-persisted-jobs'],
        queryFn: getSlurmPersistedJobs,
        staleTime: 30000,
        refetchOnWindowFocus: false,
    });
    const { data: sessions } = useQuery<AgentSession[]>({
        queryKey: ['agent-sessions'],
        queryFn: getAgentSessions,
        refetchInterval: current === 'mcp' ? 5000 : false,
        retry: false,
    });

    const logins = (connections?.hosts || []).filter(h => h.login_node);
    const done: Record<StepId, boolean> = {
        welcome: seen.includes('welcome'),
        folders: seen.includes('folders') || !!info?.user_file.exists,
        ssh: !!ssh && ssh.plugins.length > 0 && ssh.plugins.every(p => p.installed && p.up_to_date !== false),
        connect: logins.length > 0 && logins.some(isConnected),
        'first-job': (jobs?.length ?? 0) > 0,
        secrets: seen.includes('secrets'),
        mcp: (sessions?.length ?? 0) > 0,
        next: false,
    };

    const goTo = (id: StepId) => navigate({ pathname: location.pathname, hash: id === 'welcome' ? '' : id });
    const next = () => {
        if (!seen.includes(current)) {
            const updated = [...seen, current];
            setSeen(updated);
            saveSeen(updated);
        }
        if (index < STEPS.length - 1) goTo(STEPS[index + 1].id);
    };
    const restart = () => { setSeen([]); saveSeen([]); goTo('welcome'); };

    // a new step starts at the top of the page
    useEffect(() => { document.querySelector('main')?.scrollTo({ top: 0 }); }, [current]);

    const doneCount = STEPS.filter(s => s.id !== 'next' && done[s.id]).length;

    const content = info && (() => {
        switch (current) {
            case 'welcome': return <WelcomeStep info={info} />;
            case 'folders': return <FoldersCard info={info} />;
            case 'ssh': return <SshCard info={info} testOne />;
            case 'connect': return <ConnectStep connections={connections} isLoading={connectionsLoading} />;
            case 'first-job': return <FirstJobStep info={info} jobCount={jobs?.length} />;
            case 'secrets': return <SecretsCard writable={info.writable} />;
            case 'mcp': return <McpStep sessions={sessions} />;
            case 'next': return <NextStep />;
        }
    })();

    return (
        <Box p={6} maxW="1200px">
            <HStack mb={2} gap={3} color="var(--color-text)">
                <LuRocket size={24} />
                <Heading size="lg">Setup</Heading>
                <Badge variant="subtle" colorPalette={doneCount === STEPS.length - 1 ? 'green' : 'gray'}>
                    {doneCount} / {STEPS.length - 1} done
                </Badge>
            </HStack>
            <Text mb={6} color="var(--color-text-muted)">
                A guided first setup. Come back any time: the checkmarks follow what is actually configured.
            </Text>
            {isLoading && <Spinner />}
            {error && <Text color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {info && (
                <Grid templateColumns={{ base: '1fr', md: '200px minmax(0, 1fr)' }} gap={6} alignItems="start">
                    <Box position={{ md: 'sticky' }} top={{ md: 4 }}>
                        <StepList current={current} done={done} onSelect={goTo} />
                        <Button size="xs" variant="ghost" mt={3} color="var(--color-text-muted)" onClick={restart}>
                            Start over
                        </Button>
                    </Box>
                    <VStack align="stretch" gap={4} minW={0}>
                        {content}
                        <HStack justify="space-between">
                            <Button size="sm" variant="outline" disabled={index === 0} onClick={() => goTo(STEPS[index - 1].id)}>
                                <LuArrowLeft /> Back
                            </Button>
                            {index < STEPS.length - 1 && (
                                <Button size="sm" colorPalette="blue" onClick={next}>
                                    {STEPS[index].optional && !done[current] ? 'Skip' : 'Next'} <LuArrowRight />
                                </Button>
                            )}
                        </HStack>
                    </VStack>
                </Grid>
            )}
        </Box>
    );
};

export default SetupView;
