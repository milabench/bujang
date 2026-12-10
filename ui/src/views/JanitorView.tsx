import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
    Badge,
    Box,
    Button,
    Code,
    Heading,
    HStack,
    Input,
    NativeSelect,
    Spinner,
    Table,
    Text,
    VStack,
} from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    LuActivity,
    LuArchive,
    LuArrowDown,
    LuArrowUp,
    LuBrush,
    LuChartGantt,
    LuCalendarClock,
    LuGauge,
    LuHistory,
    LuRefreshCw,
    LuServer,
    LuTrash2,
} from 'react-icons/lu';
import {
    getJanitor,
    getJanitorCleanup,
    getJanitorHistory,
    janitorArchive,
    janitorPrune,
    janitorRemoveStale,
} from '../api';
import type {
    ApiError,
    JanitorArchiveResult,
    JanitorOverview,
    JanitorPeriodic,
    JanitorRun,
    JanitorSkipped,
    JanitorStaleResult,
    JanitorStat,
    JanitorStatus,
} from '../types';
import { LinkableCard, useHashScroll } from '../components/LinkableCard';
import { JanitorTimeline } from './JanitorTimeline';
import { Tooltip } from '../components/tooltip';
import { toaster } from '../toast';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';
import { NO_JOB_ID } from '../constants';

const POLL_MS = 5_000;
const OVERVIEW_KEY = ['bujang-janitor'];

const SECTIONS: { id: string; label: string }[] = [
    { id: 'running', label: 'Running now' },
    { id: 'periodic', label: 'Periodic jobs' },
    { id: 'clusters', label: 'Cluster load' },
    { id: 'timeline', label: 'Timeline' },
    { id: 'tasks', label: 'Tasks' },
    { id: 'runs', label: 'Runs' },
    { id: 'cleanup', label: 'Cleanup' },
];

const inputStyle = {
    bg: 'var(--color-input-bg)',
    borderColor: 'var(--color-input-border)',
    color: 'var(--color-text)',
} as const;

const errorMessage = (error: unknown) => (error as ApiError)?.message || String(error);
const fail = (title: string) => (error: unknown) =>
    toaster.create({ title, description: errorMessage(error), type: 'error', closable: true });

// ─── Formatting ─────────────────────────────────────────────────────

export function formatDuration(s: number | null | undefined): string {
    if (s == null) return '—';
    if (s < 1) return `${Math.round(s * 1000)} ms`;
    if (s < 60) return `${s.toFixed(s < 10 ? 2 : 1)} s`;
    if (s < 3600) return `${Math.floor(s / 60)} m ${Math.round(s % 60)} s`;
    return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} m`;
}

function ago(ts: number | null | undefined, now: number = Date.now() / 1000): string {
    if (!ts) return '—';
    const s = now - ts;
    if (s < 0) return `in ${formatDuration(-s)}`;
    if (s < 60) return `${Math.round(s)} s ago`;
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} d ago`;
}

const when = (ts: number | null | undefined) => (ts ? new Date(ts * 1000).toLocaleString() : '—');

const STATUS_COLORS: Record<JanitorStatus, string> = { ok: 'green', failed: 'red', timeout: 'orange', skipped: 'gray' };

const StatusBadge: React.FC<{ status: JanitorStatus | null | undefined; error?: string | null }> = ({ status, error }) => {
    if (!status) return <Text color="var(--color-text-muted)">—</Text>;
    const badge = <Badge size="sm" colorPalette={STATUS_COLORS[status] || 'gray'}>{status}</Badge>;
    return error ? <Tooltip content={error} showArrow>{badge}</Tooltip> : badge;
};

const Direction: React.FC<{ direction: string | null; node?: unknown }> = ({ direction, node }) => {
    if (direction === 'pull' && node) {
        // early sync: straight from the compute node the job runs on
        return (
            <Tooltip content={`early sync: compute node ${String(node)} → this machine`} showArrow>
                <Badge size="sm" variant="subtle" colorPalette="teal"><LuArrowDown /> pull ← {String(node).split('.')[0]}</Badge>
            </Tooltip>
        );
    }
    if (direction === 'pull') return <Tooltip content="pull: cluster → this machine" showArrow><Badge size="sm" variant="subtle"><LuArrowDown /> pull</Badge></Tooltip>;
    if (direction === 'push') return <Tooltip content="push: this machine → cluster" showArrow><Badge size="sm" variant="subtle" colorPalette="purple"><LuArrowUp /> push</Badge></Tooltip>;
    return <Text color="var(--color-text-muted)">—</Text>;
};

const Muted: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">{children}</Text>
);

const SubHeading: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Text fontSize="sm" fontWeight="semibold" color="var(--color-text)">{children}</Text>
);

/** Re-render every second (elapsed times of the running tasks) */
function useNow(): number {
    const [now, setNow] = useState(Date.now() / 1000);
    useEffect(() => {
        const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
        return () => window.clearInterval(timer);
    }, []);
    return now;
}

// ─── Running now + sync queue ───────────────────────────────────────

/**
 * The steps of a task (the rsync of a sync) right under it, indented; a step whose task is not in the
 * list (another filter) stays where it is, and says which task it ran in
 */
export function nestSteps<T extends { id: string; parent?: string | null; started: number }>(rows: T[]): { row: T; depth: number }[] {
    const ids = new Set(rows.map(r => r.id));
    const children = new Map<string, T[]>();
    for (const r of rows) {
        if (r.parent && ids.has(r.parent)) children.set(r.parent, [...(children.get(r.parent) ?? []), r]);
    }
    const out: { row: T; depth: number }[] = [];
    const visit = (r: T, depth: number) => {
        out.push({ row: r, depth });
        // in the order they ran
        for (const c of [...(children.get(r.id) ?? [])].sort((a, b) => a.started - b.started)) visit(c, depth + 1);
    };
    for (const r of rows) if (!(r.parent && ids.has(r.parent))) visit(r, 0);
    return out;
}

/** The name of a task: indented under its task, else with the task it ran in */
const TaskName: React.FC<{ name: string; depth: number; parentName?: string | null; tip?: string }> = ({ name, depth, parentName, tip }) => (
    <HStack gap={1} pl={depth * 4} wrap="nowrap">
        {depth > 0 && <Text as="span" color="var(--color-text-muted)">↳</Text>}
        <Tooltip content={tip || name} showArrow><span>{name}</span></Tooltip>
        {depth === 0 && parentName && (
            <Text as="span" fontFamily="body" color="var(--color-text-muted)" whiteSpace="nowrap">in {parentName}</Text>
        )}
    </HStack>
);

/** A task that runs as a step of others (rsync full: of full sync, book_keeping): "in full sync" */
const ParentsNote: React.FC<{ parents?: JanitorStat['parents'] }> = ({ parents }) => {
    const steps = (parents ?? []).filter(p => p.name);
    if (steps.length === 0) return null;
    const own = (parents ?? []).find(p => !p.name)?.runs ?? 0;
    const tip = [
        ...steps.map(p => `${p.runs} run${p.runs > 1 ? 's' : ''} in ${p.name}`),
        own ? `${own} on its own` : '',
    ].filter(Boolean).join(', ');
    return (
        <Tooltip content={tip} showArrow>
            <Text as="span" fontFamily="body" color="var(--color-text-muted)" whiteSpace="nowrap">
                in {steps.map(p => p.name).join(', ')}{own ? ' +' : ''}
            </Text>
        </Tooltip>
    );
};

const RunningCard: React.FC<{ data: JanitorOverview }> = ({ data }) => {
    const now = useNow();
    return (
        <LinkableCard
            id="running"
            icon={<LuActivity />}
            title="Running now"
            subtitle="The background tasks in progress (rsync, ssh, book keeping, ...) and the rsyncs waiting for their cluster."
        >
            {data.active.length === 0 ? <Muted>Nothing running.</Muted> : (
                <Table.Root size="sm" variant="outline">
                    <Table.Header>
                        <Table.Row>
                            {['Task', 'Kind', 'Cluster', 'Started', 'Running for', 'pid'].map(h => <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>)}
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {nestSteps(data.active).map(({ row: t, depth }) => (
                            <Table.Row key={t.id}>
                                <Table.Cell fontFamily="mono" fontSize="xs">
                                    <TaskName name={t.name} depth={depth} parentName={t.parent_name} tip={String(t.detail?.command ?? '')} />
                                </Table.Cell>
                                <Table.Cell><Badge size="sm" variant="subtle">{t.kind}</Badge></Table.Cell>
                                <Table.Cell>{t.cluster || '—'}</Table.Cell>
                                <Table.Cell fontSize="xs">{when(t.started)}</Table.Cell>
                                <Table.Cell>{formatDuration(now - t.started)}</Table.Cell>
                                <Table.Cell fontSize="xs" color="var(--color-text-muted)">{t.pid ?? '—'}</Table.Cell>
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
            )}
            <Box>
                <SubHeading>Sync queue</SubHeading>
                <Text fontSize="sm" color="var(--color-text-muted)" mb={2}>
                    One rsync per cluster at a time, first come first served, shared by the server and the CLI commands.
                </Text>
                {data.queue.length === 0 ? <Muted>Empty.</Muted> : (
                    <Table.Root size="sm" variant="outline">
                        <Table.Header>
                            <Table.Row>
                                {['Cluster', 'For', 'State', 'Queued'].map(h => <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>)}
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {data.queue.map(q => (
                                <Table.Row key={q.id}>
                                    <Table.Cell>{q.cluster}</Table.Cell>
                                    <Table.Cell fontFamily="mono" fontSize="xs">{q.what || '—'}</Table.Cell>
                                    <Table.Cell>
                                        {q.started
                                            ? <Badge size="sm" colorPalette="blue">running {formatDuration(now - q.started)}</Badge>
                                            : <Badge size="sm" colorPalette="yellow">waiting</Badge>}
                                    </Table.Cell>
                                    <Table.Cell fontSize="xs">{ago(q.queued, now)}</Table.Cell>
                                </Table.Row>
                            ))}
                        </Table.Body>
                    </Table.Root>
                )}
            </Box>
        </LinkableCard>
    );
};

// ─── Periodic jobs ──────────────────────────────────────────────────

const PERIODIC_HELP: Record<string, string> = {
    'job status': 'the state of the jobs of the cluster that are not over: their accounting (sacct), the state of the ssh steps (a step whose runner died is LOST). A job seen over stops the sync of its cluster.',
    'full sync': 'pulls the job folders of the cluster while it has unfinished jobs (rsync), then updates the index of the jobs page for what changed. A slow rsync asks for a book keeping.',
    book_keeping: 'full rsync of the cluster, accounting of the finished jobs, then removal of their folders on the cluster. Also runs when a sync of the cluster is slow.',
    reindex: 'every job folder against the index, then the organizer folders',
    scheduled_check: 'submits the scheduled jobs that are due',
    janitor_prune: 'removes the history older than the retention',
    index: 'every job folder against the index (after the book keeping)',
    organize: 'the organizer folders (clusters/, experiments/, groups/)',
};

/** The tasks of one name (full sync, book_keeping: one per cluster) as one row */
interface PeriodicGroup {
    name: string;
    members: JanitorPeriodic[];
}

function groupPeriodic(rows: JanitorPeriodic[]): PeriodicGroup[] {
    const groups = new Map<string, JanitorPeriodic[]>();
    for (const p of rows) groups.set(p.name, [...(groups.get(p.name) ?? []), p]);
    return [...groups.entries()].map(([name, members]) => ({ name, members }));
}

/** The soonest next run, the latest last run, the ones running now */
function summarize(members: JanitorPeriodic[]) {
    const nexts = members.map(m => m.next_run).filter((t): t is number => !!t);
    const lasts = members.map(m => m.last).filter((l): l is JanitorRun => !!l);
    return {
        next: nexts.length ? Math.min(...nexts) : null,
        requested: members.some(m => m.requested),
        running: members.filter(m => m.running).map(m => m.cluster || m.name),
        last: lasts.length ? lasts.reduce((a, b) => (b.ended > a.ended ? b : a)) : null,
        interval: members[0]?.interval ?? null,
    };
}

const PeriodicCells: React.FC<{ next: number | null; requested: boolean | number | null; running: boolean | string[]; last: JanitorRun | null; interval: number | null }> = ({ next, requested, running, last, interval }) => {
    const runningText = Array.isArray(running) ? (running.length ? `running: ${running.join(', ')}` : '') : (running ? 'running now' : '');
    return (
        <>
            <Table.Cell>{interval ? formatDuration(interval) : 'when due'}</Table.Cell>
            <Table.Cell fontSize="xs">
                {runningText || (next ? <Tooltip content={when(next)} showArrow><span>{requested ? 'asked, ' : ''}{ago(next)}</span></Tooltip> : '—')}
            </Table.Cell>
            <Table.Cell fontSize="xs">{last ? <Tooltip content={when(last.ended)} showArrow><span>{ago(last.ended)}</span></Tooltip> : 'never'}</Table.Cell>
            <Table.Cell>{formatDuration(last?.duration)}</Table.Cell>
            <Table.Cell fontSize="xs"><Bytes bytesIn={last?.bytes_in} bytesOut={last?.bytes_out} /></Table.Cell>
            <Table.Cell><StatusBadge status={last?.status} error={last?.error} /></Table.Cell>
        </>
    );
};

/** One cluster of a per-cluster task: a chip colored by its last run, the details in its tooltip */
const ClusterChip: React.FC<{ p: JanitorPeriodic }> = ({ p }) => {
    const status = p.running ? 'running' : p.last?.status;
    const tip = [
        p.cluster,
        p.running ? 'running now' : p.next_run ? `next ${p.requested ? '(asked) ' : ''}${ago(p.next_run)}` : 'nothing planned',
        p.last ? `last ${ago(p.last.ended)}, took ${formatDuration(p.last.duration)}: ${p.last.status}` : 'never ran (no job on it)',
        p.last?.error || '',
    ].filter(Boolean).join('\n');
    return (
        <Tooltip content={<Text whiteSpace="pre-line">{tip}</Text>} showArrow>
            <Badge size="xs" variant={p.last || p.running ? 'subtle' : 'outline'}
                colorPalette={status === 'running' ? 'blue' : status ? STATUS_COLORS[status as JanitorStatus] || 'gray' : 'gray'}
                fontFamily="mono">
                {p.cluster}
            </Badge>
        </Tooltip>
    );
};

const PeriodicCard: React.FC<{ data: JanitorOverview }> = ({ data }) => {
    const groups = useMemo(() => groupPeriodic(data.periodic), [data.periodic]);
    return (
        <LinkableCard id="periodic" icon={<LuCalendarClock />} title="Periodic jobs" subtitle="What runs on its own, when it runs next and how its last run went. The sync and the book keeping run per cluster: hover a cluster for its own runs.">
            {groups.length === 0 ? <Muted>No periodic job (the server has not started its background tasks).</Muted> : (
                <Table.Root size="sm" variant="outline">
                    <Table.Header>
                        <Table.Row>
                            {['Job', 'Clusters', 'What it does', 'Every', 'Next run', 'Last run', 'Took', 'Data', 'Status'].map(h => <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>)}
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {groups.map(g => {
                            const perCluster = g.members.some(m => m.cluster);
                            return (
                                <Table.Row key={g.name}>
                                    <Table.Cell>
                                        <Tooltip content={PERIODIC_HELP[g.name] || g.name} showArrow>
                                            <Text fontFamily="mono" fontSize="xs">{g.name}</Text>
                                        </Tooltip>
                                    </Table.Cell>
                                    <Table.Cell maxW="260px">
                                        {perCluster
                                            ? <HStack gap={1} flexWrap="wrap">{g.members.map(p => <ClusterChip key={p.id} p={p} />)}</HStack>
                                            : <Text fontSize="xs" color="var(--color-text-muted)">—</Text>}
                                    </Table.Cell>
                                    <Table.Cell fontSize="xs" color="var(--color-text-muted)" maxW="380px">{PERIODIC_HELP[g.name] || '—'}</Table.Cell>
                                    <PeriodicCells {...summarize(g.members)} />
                                </Table.Row>
                            );
                        })}
                    </Table.Body>
                </Table.Root>
            )}
        </LinkableCard>
    );
};

// ─── Runs ───────────────────────────────────────────────────────────

export function formatBytes(n: number | null | undefined): string {
    if (n == null) return '—';
    if (n < 1024) return `${n} B`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let v = n / 1024;
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

/** in ↓ / out ↑, the side that moved data */
const Bytes: React.FC<{ bytesIn: number | null | undefined; bytesOut: number | null | undefined }> = ({ bytesIn, bytesOut }) => {
    if (bytesIn == null && bytesOut == null) return <Text color="var(--color-text-muted)">—</Text>;
    return (
        <Tooltip content={`received ${formatBytes(bytesIn ?? 0)}, sent ${formatBytes(bytesOut ?? 0)}`} showArrow>
            <Text as="span" whiteSpace="nowrap">
                {bytesIn ? <>↓ {formatBytes(bytesIn)}</> : null}
                {bytesIn && bytesOut ? ' ' : null}
                {bytesOut ? <>↑ {formatBytes(bytesOut)}</> : null}
                {!bytesIn && !bytesOut ? '0 B' : null}
            </Text>
        </Tooltip>
    );
};

const RunsTable: React.FC<{ runs: JanitorRun[] }> = ({ runs }) => (
    <Box overflowX="auto" maxH="480px" overflowY="auto">
        <Table.Root size="sm" variant="outline" stickyHeader>
            {/* the frozen header carries its own background, above the rows scrolling under it */}
            <Table.Header bg="bg.muted" zIndex={1}>
                <Table.Row>
                    {['When', 'Task', 'Cluster', 'Way', 'Took', 'Waited', 'Data', 'Status', 'Detail'].map(h => (
                        <Table.ColumnHeader key={h} bg="bg.muted">{h}</Table.ColumnHeader>
                    ))}
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {nestSteps(runs).map(({ row: r, depth }) => {
                    const d = r.detail || {};
                    const detail = [
                        d.jr_job_id ? `job ${d.jr_job_id}` : '',
                        d.files != null ? `${d.files} files transferred` : '',
                        d.http_status ? `HTTP ${d.http_status}` : '',
                        d.changed != null ? `${d.changed} jobs changed` : '',
                        d.moved != null ? `${d.moved} moved` : '',
                        d.removed != null ? `${d.removed} removed` : '',
                        d.remaining != null ? `${d.remaining} left on the cluster` : '',
                    ].filter(Boolean).join(', ');
                    return (
                        <Table.Row key={r.id}>
                            <Table.Cell fontSize="xs" whiteSpace="nowrap"><Tooltip content={when(r.started)} showArrow><span>{ago(r.started)}</span></Tooltip></Table.Cell>
                            <Table.Cell fontFamily="mono" fontSize="xs">
                                <TaskName name={r.name} depth={depth} parentName={r.parent_name} tip={String(d.command ?? '')} />
                            </Table.Cell>
                            <Table.Cell>{r.cluster || '—'}</Table.Cell>
                            <Table.Cell><Direction direction={r.direction} node={d.node} /></Table.Cell>
                            <Table.Cell whiteSpace="nowrap">{formatDuration(r.duration)}</Table.Cell>
                            <Table.Cell whiteSpace="nowrap" color="var(--color-text-muted)">{r.waited ? formatDuration(r.waited) : '—'}</Table.Cell>
                            <Table.Cell fontSize="xs"><Bytes bytesIn={r.bytes_in} bytesOut={r.bytes_out} /></Table.Cell>
                            <Table.Cell><StatusBadge status={r.status} error={r.error} /></Table.Cell>
                            <Table.Cell fontSize="xs" color="var(--color-text-muted)">{detail || '—'}</Table.Cell>
                        </Table.Row>
                    );
                })}
            </Table.Body>
        </Table.Root>
    </Box>
);

const Select: React.FC<{ value: string; onChange: (v: string) => void; options: [string, string][]; w?: string }> = ({ value, onChange, options, w = '160px' }) => (
    <NativeSelect.Root size="sm" w={w}>
        <NativeSelect.Field {...inputStyle} value={value} onChange={(e) => onChange(e.target.value)}>
            {options.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
        </NativeSelect.Field>
        <NativeSelect.Indicator />
    </NativeSelect.Root>
);

// ─── Clusters ───────────────────────────────────────────────────────

const ClustersCard: React.FC<{ data: JanitorOverview }> = ({ data }) => {
    const clusters = Object.entries(data.clusters).sort(([a], [b]) => a.localeCompare(b));
    return (
        <LinkableCard
            id="clusters"
            icon={<LuServer />}
            title="Cluster load"
            subtitle="What bujang asked of each cluster over the last 24 hours: every ssh, rsync and scp, the time they took and the data they moved (↓ to this machine, ↑ to the cluster)."
        >
            {clusters.length === 0 ? <Muted>No call to a cluster in the last 24 hours.</Muted> : (
                <Table.Root size="sm" variant="outline">
                    <Table.Header>
                        <Table.Row>
                            {['Cluster', 'Calls', 'of which rsync', 'Time spent', 'Waited in the queue', 'Data', 'Failures'].map(h => <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>)}
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {clusters.map(([name, c]) => (
                            <Table.Row key={name}>
                                <Table.Cell fontWeight="semibold">{name}</Table.Cell>
                                <Table.Cell>{c.calls}</Table.Cell>
                                <Table.Cell>{c.rsyncs}</Table.Cell>
                                <Table.Cell>{formatDuration(c.seconds)}</Table.Cell>
                                <Table.Cell>{formatDuration(c.waited)}</Table.Cell>
                                <Table.Cell><Bytes bytesIn={c.bytes_in} bytesOut={c.bytes_out} /></Table.Cell>
                                <Table.Cell>{c.failures ? <Badge size="sm" colorPalette="red">{c.failures}</Badge> : 0}</Table.Cell>
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
            )}
        </LinkableCard>
    );
};

// ─── Tasks: totals, then the runs ───────────────────────────────────

const KINDS: [string, string][] = [
    ['', 'All kinds'], ['periodic', 'periodic'], ['submit', 'submissions'], ['rsync', 'rsync'], ['scp', 'scp'], ['ssh', 'ssh'],
    ['request', 'slow requests (> 1 s)'], ['cleanup', 'cleanups'],
];

const TasksCard: React.FC<{ data: JanitorOverview }> = ({ data }) => {
    const queryClient = useQueryClient();
    const [period, setPeriod] = useState<'day' | 'week'>('day');
    const [kind, setKind] = useState('');
    const [cluster, setCluster] = useState('');
    const [status, setStatus] = useState('');
    const [selected, setSelected] = useState<JanitorStat | null>(null);
    const clusters = useMemo(() => Object.keys(data.clusters).sort(), [data.clusters]);
    // slow requests (the pages, not the background) only when asked for
    const shownKind = (k: string) => (kind ? k === kind : k !== 'request');
    const stats = data.stats[period].filter(s => shownKind(s.kind) && (!cluster || s.cluster === cluster));

    const { data: history, isLoading } = useQuery({
        queryKey: ['bujang-janitor-history', kind, cluster, status, selected?.name, selected?.cluster],
        queryFn: () => getJanitorHistory({
            kind: (selected?.kind ?? kind) || undefined,
            name: selected?.name,
            cluster: (selected ? selected.cluster : cluster) || undefined,
            status: status || undefined,
            limit: 300,
        }),
        refetchInterval: POLL_MS,
    });
    const prune = useMutation({
        mutationFn: janitorPrune,
        onSuccess: (out) => {
            toaster.create({ title: `Removed ${out.removed} old runs`, type: 'success' });
            queryClient.invalidateQueries({ queryKey: ['bujang-janitor-history'] });
        },
        onError: fail('Could not prune the history'),
    });
    const key = (s: JanitorStat) => `${s.name}|${s.kind}|${s.cluster}`;

    // two cards sharing their filters: the totals (Tasks), and the runs behind them (Runs)
    return (
        <>
        <LinkableCard
            id="tasks"
            icon={<LuGauge />}
            title="Tasks"
            subtitle={<>
                The totals per background task, slowest in total first. Requests slower than a second are here too.
                Click a row to see its runs below.
            </>}
        >
            <HStack gap={2} wrap="wrap">
                <Select value={period} onChange={(v) => setPeriod(v as 'day' | 'week')} options={[['day', 'Last 24 hours'], ['week', 'Last 7 days']]} w="150px" />
                <Select value={kind} onChange={(v) => { setKind(v); setSelected(null); }} options={KINDS} />
                <Select value={cluster} onChange={(v) => { setCluster(v); setSelected(null); }} options={[['', 'All clusters'], ...clusters.map(c => [c, c] as [string, string])]} />
            </HStack>
            {stats.length === 0 ? <Muted>Nothing recorded yet.</Muted> : (
                <Box overflowX="auto">
                    <Table.Root size="sm" variant="outline" interactive>
                        <Table.Header>
                            <Table.Row>
                                {['Task', 'Kind', 'Cluster', 'Runs', 'Failed', 'Mean', 'p95', 'Max', 'Total', 'Data', 'Last'].map(h => (
                                    <Table.ColumnHeader key={h} textAlign={['Task', 'Kind', 'Cluster', 'Data', 'Last'].includes(h) ? 'start' : 'end'}>{h}</Table.ColumnHeader>
                                ))}
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {stats.map(s => {
                                const active = selected && key(selected) === key(s);
                                return (
                                    <Table.Row key={key(s)} cursor="pointer" bg={active ? 'var(--color-bg-stripe)' : undefined}
                                               onClick={() => setSelected(active ? null : s)}>
                                        <Table.Cell fontFamily="mono" fontSize="xs">
                                            <HStack gap={1} wrap="nowrap">
                                                <Tooltip content={PERIODIC_HELP[s.name] || s.name} showArrow><span>{s.name}</span></Tooltip>
                                                <ParentsNote parents={s.parents} />
                                            </HStack>
                                        </Table.Cell>
                                        <Table.Cell><Badge size="sm" variant="subtle">{s.kind}</Badge></Table.Cell>
                                        <Table.Cell>{s.cluster || '—'}</Table.Cell>
                                        <Table.Cell textAlign="end">{s.runs}</Table.Cell>
                                        <Table.Cell textAlign="end">{s.failures ? <Badge size="sm" colorPalette="red">{s.failures}</Badge> : 0}</Table.Cell>
                                        <Table.Cell textAlign="end">{formatDuration(s.mean)}</Table.Cell>
                                        <Table.Cell textAlign="end">{formatDuration(s.p95)}</Table.Cell>
                                        <Table.Cell textAlign="end">{formatDuration(s.max)}</Table.Cell>
                                        <Table.Cell textAlign="end" fontWeight="semibold">{formatDuration(s.total)}</Table.Cell>
                                        <Table.Cell fontSize="xs"><Bytes bytesIn={s.bytes_in} bytesOut={s.bytes_out} /></Table.Cell>
                                        <Table.Cell><StatusBadge status={s.last_status} /></Table.Cell>
                                    </Table.Row>
                                );
                            })}
                        </Table.Body>
                    </Table.Root>
                </Box>
            )}
        </LinkableCard>
        <LinkableCard
            id="runs"
            icon={<LuHistory />}
            title={selected ? `Runs of ${selected.name}${selected.cluster ? ` on ${selected.cluster}` : ''}` : 'Runs'}
            subtitle={<>
                Every run, most recent first{selected ? '' : ', with the kind and cluster chosen in Tasks'}. Kept{' '}
                {data.history_days} days (<Code fontSize="xs">task_history_days</Code>), pruned once a day.
            </>}
            actions={<Button size="xs" variant="outline" loading={prune.isPending} onClick={() => prune.mutate()}>Prune now</Button>}
        >
            <HStack gap={2} wrap="wrap">
                <Select value={status} onChange={setStatus} options={[['', 'Any status'], ['ok', 'ok'], ['failed', 'failed'], ['timeout', 'timeout'], ['skipped', 'skipped']]} w="140px" />
                {selected && <Button size="xs" variant="ghost" onClick={() => setSelected(null)}>Show every task</Button>}
            </HStack>
            {isLoading ? <Spinner /> : history && history.runs.length > 0
                ? <RunsTable runs={selected ? history.runs : history.runs.filter(r => shownKind(r.kind))} />
                : <Muted>None recorded.</Muted>}
        </LinkableCard>
        </>
    );
};

// ─── Cleanup ────────────────────────────────────────────────────────

const SkippedList: React.FC<{ skipped: JanitorSkipped[] }> = ({ skipped }) => {
    if (!skipped.length) return null;
    const byReason: Record<string, string[]> = {};
    for (const s of skipped) (byReason[s.reason] ||= []).push(s.jr_job_id);
    return (
        <VStack align="stretch" gap={1}>
            {Object.entries(byReason).map(([reason, ids]) => (
                <Text key={reason} fontSize="xs" color="var(--color-text-muted)">
                    left alone, {reason} ({ids.length}): {ids.slice(0, 12).join(', ')}{ids.length > 12 ? ', …' : ''}
                </Text>
            ))}
        </VStack>
    );
};

const ArchiveTool: React.FC = () => {
    const queryClient = useQueryClient();
    const paths = useBujangPaths();
    const { data: info } = useQuery({ queryKey: ['bujang-janitor-cleanup'], queryFn: getJanitorCleanup });
    const [organizer, setOrganizer] = useState('experiments');
    const [value, setValue] = useState('');
    const [plan, setPlan] = useState<JanitorArchiveResult | null>(null);
    const organizers = info?.organizers ?? [];
    const values = organizers.find(o => o.name === organizer)?.values ?? [];
    useEffect(() => { if (organizers.length && !organizers.some(o => o.name === organizer)) setOrganizer(organizers[0].name); }, [organizers, organizer]);

    const preview = useMutation({
        mutationFn: () => janitorArchive({ organizer, value: value || null, dry_run: true }),
        onSuccess: setPlan,
        onError: fail('Preview failed'),
    });
    const apply = useMutation({
        mutationFn: () => janitorArchive({ organizer, value: value || null, dry_run: false }),
        onSuccess: (out) => {
            setPlan(null);
            toaster.create({ title: `Archived ${out.moved?.length ?? 0} job folders`, type: 'success' });
            queryClient.invalidateQueries({ queryKey: ['bujang-janitor-cleanup'] });
            queryClient.invalidateQueries({ queryKey: OVERVIEW_KEY });
        },
        onError: fail('Archive failed'),
    });

    return (
        <Box>
            <HStack gap={2} mb={1}><LuArchive /><SubHeading>Archive an experiment, a group or a project</SubHeading></HStack>
            <Text fontSize="sm" color="var(--color-text-muted)" mb={3}>
                Moves the job folders out of <Code fontSize="xs">jobs/</Code> into <Code fontSize="xs">&lt;organizer&gt;/&lt;value&gt;/</Code>:
                the link there becomes the folder itself, so <Code fontSize="xs">jobs/</Code> keeps only what is still moving.
                The jobs stay on every page. A pipeline run moves with its steps: the run folder, its steps inside it.
                Jobs not over or still on their cluster are left where they are (a run with such a step too).
                A registered project's jobs go into its repository (<Code fontSize="xs">&lt;repo&gt;/&lt;folder&gt;/jobs/</Code>).
            </Text>
            <HStack gap={2} wrap="wrap">
                <Select value={organizer} onChange={(v) => { setOrganizer(v); setValue(''); setPlan(null); }}
                        options={organizers.map(o => [o.name, o.name] as [string, string])} />
                <Select value={value} onChange={(v) => { setValue(v); setPlan(null); }} w="240px"
                        options={[['', `every ${organizer} folder`], ...values.map(v => [v.value, `${v.value} (${v.jobs})`] as [string, string])]} />
                <Button size="sm" variant="outline" colorPalette="blue" loading={preview.isPending} onClick={() => preview.mutate()}>Preview</Button>
            </HStack>
            {plan && (
                <VStack align="stretch" gap={2} mt={3}>
                    {(plan.would_move ?? []).length === 0
                        ? <Muted>Nothing to move.</Muted>
                        : (
                            <>
                                <Text fontSize="sm" color="var(--color-text)">{plan.would_move!.length} job folders move:</Text>
                                <Box maxH="200px" overflowY="auto" fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">
                                    {plan.would_move!.map(m => (
                                        <Box key={m.jr_job_id}>
                                            <Link to={paths.jobLogs(NO_JOB_ID, m.jr_job_id)}>{m.jr_job_id}</Link>: {m.from} → {m.to}
                                        </Box>
                                    ))}
                                </Box>
                            </>
                        )}
                    <SkippedList skipped={plan.skipped} />
                    <HStack gap={2}>
                        {(plan.would_move ?? []).length > 0 && (
                            <Button size="sm" colorPalette="blue" loading={apply.isPending} onClick={() => apply.mutate()}>
                                Move {plan.would_move!.length} folders
                            </Button>
                        )}
                        <Button size="sm" variant="ghost" onClick={() => setPlan(null)}>Cancel</Button>
                    </HStack>
                </VStack>
            )}
        </Box>
    );
};

const StaleTool: React.FC = () => {
    const queryClient = useQueryClient();
    const [days, setDays] = useState(7);
    const [plan, setPlan] = useState<JanitorStaleResult | null>(null);
    const preview = useMutation({
        mutationFn: () => janitorRemoveStale({ older_than_days: days, dry_run: true }),
        onSuccess: setPlan,
        onError: fail('Preview failed'),
    });
    const apply = useMutation({
        mutationFn: () => janitorRemoveStale({ older_than_days: days, dry_run: false }),
        onSuccess: (out) => {
            setPlan(null);
            toaster.create({ title: `Removed ${out.removed?.length ?? 0} job folders`, type: 'success' });
            queryClient.invalidateQueries({ queryKey: OVERVIEW_KEY });
        },
        onError: fail('Removal failed'),
    });
    return (
        <Box borderTopWidth="1px" borderColor="var(--color-border)" pt={4}>
            <HStack gap={2} mb={1}><LuTrash2 /><SubHeading>Remove the jobs that never ran</SubHeading></HStack>
            <Text fontSize="sm" color="var(--color-text-muted)" mb={3}>
                Job folders older than the limit with no log (<Code fontSize="xs">log.stdout</Code> / <Code fontSize="xs">log.stderr</Code> missing
                or empty) and no result (nothing in <Code fontSize="xs">output/</Code>): a submission that failed, a job cancelled while pending.
                Important jobs, jobs in a group, jobs not over and jobs still on their cluster stay.
            </Text>
            <HStack gap={2} wrap="wrap">
                <Text fontSize="sm" color="var(--color-text-muted)">older than</Text>
                <Input {...inputStyle} size="sm" type="number" w="80px" min={1} value={days}
                       onChange={(e) => { setDays(Math.max(1, Number(e.target.value) || 7)); setPlan(null); }} />
                <Text fontSize="sm" color="var(--color-text-muted)">days</Text>
                <Button size="sm" variant="outline" colorPalette="blue" loading={preview.isPending} onClick={() => preview.mutate()}>Preview</Button>
            </HStack>
            {plan && (
                <VStack align="stretch" gap={2} mt={3}>
                    {(plan.would_remove ?? []).length === 0 ? <Muted>Nothing to remove.</Muted> : (
                        <>
                            <Text fontSize="sm" color="var(--color-text)">{plan.would_remove!.length} job folders go:</Text>
                            <Box maxH="200px" overflowY="auto" fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">
                                {plan.would_remove!.map(r => (
                                    <Box key={r.jr_job_id}>{r.folder} · {r.cluster || '—'} · {ago(r.modified)}</Box>
                                ))}
                            </Box>
                        </>
                    )}
                    <SkippedList skipped={plan.skipped} />
                    <HStack gap={2}>
                        {(plan.would_remove ?? []).length > 0 && (
                            <Button size="sm" colorPalette="red" loading={apply.isPending} onClick={() => apply.mutate()}>
                                Remove {plan.would_remove!.length} folders
                            </Button>
                        )}
                        <Button size="sm" variant="ghost" onClick={() => setPlan(null)}>Cancel</Button>
                    </HStack>
                </VStack>
            )}
        </Box>
    );
};

const CleanupCard: React.FC = () => (
    <LinkableCard
        id="cleanup"
        icon={<LuBrush />}
        title="Cleanup"
        subtitle="Keep the job folder small: the pages and the background sync go faster. Both actions preview first; asking the clusters what they still hold takes a few seconds."
    >
        <ArchiveTool />
        <StaleTool />
    </LinkableCard>
);

// ─── Page ───────────────────────────────────────────────────────────

export const JanitorView: React.FC = () => {
    usePageTitle('Janitor');
    const paths = useBujangPaths();
    const { data, isLoading, error, refetch, isFetching } = useQuery<JanitorOverview>({
        queryKey: OVERVIEW_KEY,
        queryFn: getJanitor,
        refetchInterval: POLL_MS,
    });
    useHashScroll(!!data);

    return (
        <Box p={6} maxW="1200px">
            <HStack mb={2} gap={3} color="var(--color-text)" justify="space-between">
                <HStack gap={3}>
                    <LuBrush size={24} />
                    <Heading size="lg">Janitor</Heading>
                </HStack>
                <Button size="sm" variant="ghost" loading={isFetching} onClick={() => refetch()}><LuRefreshCw /> Refresh</Button>
            </HStack>
            <Text mb={3} color="var(--color-text-muted)">
                What bujang does in the background, how long it takes and how hard it uses the clusters, and the cleanups
                that keep it fast.
            </Text>
            <HStack mb={6} gap={2} wrap="wrap">
                {SECTIONS.map(s => (
                    <Link key={s.id} to={paths.janitor(s.id)}>
                        <Badge variant="outline" cursor="pointer">{s.label}</Badge>
                    </Link>
                ))}
            </HStack>
            {isLoading && <Spinner />}
            {error && <Text color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {data && (
                <VStack align="stretch" gap={6}>
                    <RunningCard data={data} />
                    <PeriodicCard data={data} />
                    <ClustersCard data={data} />
                    <LinkableCard
                        id="timeline"
                        icon={<LuChartGantt />}
                        title="Timeline"
                        subtitle="When each periodic task ran over the last 24 hours, and for how long: one lane per cluster and task."
                    >
                        <JanitorTimeline />
                    </LinkableCard>
                    <TasksCard data={data} />
                    <CleanupCard />
                </VStack>
            )}
        </Box>
    );
};

export default JanitorView;
