import React from 'react';
import { Badge, Box, Button, Code, Heading, HStack, SimpleGrid, Spinner, Table, Text, VStack } from '@chakra-ui/react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuArrowDown, LuArrowUp, LuArrowUpDown, LuCpu, LuRefreshCw, LuTriangleAlert } from 'react-icons/lu';
import { getClusterSinfo, getSlurmClusters, refreshClusterSinfo } from '../api';
import type { SlurmCluster } from '../api';
import type { ApiError, ClusterSinfo, GpuDigest, GpuKind } from '../types';
import { LinkableCard, useHashScroll } from '../components/LinkableCard';
import { ColumnFilter, compare } from './JobsTable';
import { Tooltip } from '../components/tooltip';
import { toaster } from '../toast';
import { usePageTitle } from '../hooks/usePageTitle';

// while the server asks a cluster in the background, poll this often; else every minute (the server asks
// the cluster what is allocated every 5 minutes at most, the partitions once a day)
const POLL_MS = 10_000;
const MAX_FAST_POLLS = 6;
const USAGE_POLL_MS = 60_000;

const sinfoKey = (name: string) => ['bujang-cluster-sinfo', name];
const errorMessage = (error: unknown) => (error as ApiError)?.message || String(error);

// ─── Formatting ─────────────────────────────────────────────────────

function ago(ts: number | null | undefined): string {
    if (!ts) return 'never';
    const s = Date.now() / 1000 - ts;
    if (s < 60) return 'just now';
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} d ago`;
}

function memory(mb: number | null | undefined): string {
    if (!mb) return '—';
    if (mb >= 1024 * 1024) return `${(mb / 1024 / 1024).toFixed(1)} TB`;
    return `${Math.round(mb / 1024)} GB`;
}

const STATE_COLORS: Record<string, string> = {
    IDLE: 'var(--color-status-completed)',
    MIXED: 'var(--color-status-running)',
    ALLOCATED: 'var(--color-status-pending)',
    COMPLETING: 'var(--color-status-pending)',
    DOWN: 'var(--color-status-failed)',
};

// ─── Pieces ─────────────────────────────────────────────────────────

const Muted: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">{children}</Text>
);

/** allocated / total as a thin bar with the numbers (`format`: how to write them) */
const Usage: React.FC<{ used?: number | null; total?: number | null; label?: string; format?: (n: number) => string }> = ({
    used: usedOr, total: totalOr, label, format = (n) => n.toLocaleString(),
}) => {
    // an older server (or a reload half done) may leave a field out: count it as 0, do not break the page
    const used = usedOr ?? 0;
    const total = totalOr ?? 0;
    const pct = total > 0 ? Math.min(100, (100 * used) / total) : 0;
    const full = pct >= 90;
    return (
        <Tooltip content={`${label ? `${label}: ` : ''}${format(used)} of ${format(total)} allocated (${pct.toFixed(0)}%)`}>
            <Box minW="110px">
                <Text fontSize="xs" color="var(--color-text)" fontFamily="mono">
                    {label && <Text as="span" color="var(--color-text-muted)">{label} </Text>}
                    {format(used)} / {format(total)}
                </Text>
                <Box h="4px" bg="var(--color-border)" borderRadius="full" overflow="hidden" mt="2px">
                    <Box h="100%" w={`${pct}%`} bg={full ? 'var(--color-status-failed)' : 'var(--color-primary)'} />
                </Box>
            </Box>
        </Tooltip>
    );
};

const NodeStates: React.FC<{ states: Record<string, number>; unavailable: number }> = ({ states, unavailable }) => (
    <HStack gap={1} wrap="wrap">
        {Object.entries(states).sort(([, a], [, b]) => b - a).map(([state, n]) => (
            <Badge key={state} variant="outline" fontSize="2xs" color={STATE_COLORS[state] ?? 'var(--color-text-muted)'}>
                {n} {state.toLowerCase()}
            </Badge>
        ))}
        {unavailable > 0 && (
            <Tooltip content="nodes that cannot run jobs: down, drained, not responding">
                <Badge variant="outline" fontSize="2xs" color="var(--color-status-failed)">{unavailable} unavailable</Badge>
            </Tooltip>
        )}
    </HStack>
);

/** free GPUs (or slices) on usable nodes, and those stuck on nodes that cannot run jobs */
const Free: React.FC<{ k: GpuKind; label?: string }> = ({ k, label }) => (
    <Tooltip content={k.unavailable ? `${k.unavailable} more on nodes that cannot run jobs` : 'unallocated, on nodes that can run jobs'}>
        <Text fontSize="xs" fontFamily="mono" whiteSpace="nowrap">
            {label && <Text as="span" color="var(--color-text-muted)">{label} </Text>}
            <Text as="span" fontWeight="semibold" color={k.free ? 'var(--color-status-completed)' : 'var(--color-text-muted)'}>{k.free}</Text>
            {k.unavailable > 0 && <Text as="span" color="var(--color-status-failed)"> +{k.unavailable} down</Text>}
        </Text>
    </Tooltip>
);

// ─── The table: every kind of node of every cluster ─────────────────

/** a kind of node (the GPUs it has) on one cluster */
interface Row {
    cluster: string;
    d: GpuDigest;
}

const kindsOf = (r: Row) => r.d.kinds ?? [];
const sum = (r: Row, key: 'total' | 'allocated' | 'free' | 'unavailable') => kindsOf(r).reduce((n, k) => n + (k[key] ?? 0), 0);
const ratio = (used: number, total: number) => (total > 0 ? used / total : null);
const gpuName = (r: Row) => r.d.type?.replace(/ MIG$/, '') ?? 'no GPU';

type ColumnId = 'cluster' | 'gpu' | 'node' | 'nodes' | 'gpus' | 'allocated' | 'free' | 'cpus' | 'memory';

interface Column {
    id: ColumnId;
    label: string;
    /** 'values': tick any of the values in the rows */
    filter: 'values' | null;
    text: (r: Row) => string;
    sort: (r: Row) => string | number | null;
    hint?: string;
    cell: (r: Row) => React.ReactNode;
}

const COLUMNS: Column[] = [
    {
        id: 'cluster', label: 'Cluster', filter: 'values', text: (r) => r.cluster, sort: (r) => r.cluster,
        cell: (r) => <Text fontSize="xs" fontWeight="semibold" color="var(--color-text)">{r.cluster}</Text>,
    },
    {
        id: 'gpu', label: 'GPU', filter: 'values', text: gpuName, sort: (r) => r.d.type ?? '',
        cell: (r) => (r.d.type ? (
            <HStack gap={1}>
                <Code fontSize="xs">{gpuName(r)}</Code>
                {r.d.mig && (
                    <Tooltip content={`each GPU split in MIG slices: ${kindsOf(r).map(k => `${k.per_node / (r.d.node_gpus || 1)}× ${k.type}`).join(' + ')}`}>
                        <Badge variant="outline" fontSize="2xs">MIG</Badge>
                    </Tooltip>
                )}
            </HStack>
        ) : <Text fontSize="xs" color="var(--color-text-muted)">no GPU</Text>),
    },
    {
        id: 'node', label: 'Node', filter: null, hint: 'what one node has',
        text: () => '', sort: (r) => r.d.node_gpus * 1e9 + r.d.node_memory_mb,
        cell: (r) => (
            <Text fontSize="xs" fontFamily="mono" whiteSpace="nowrap">
                {r.d.node_gpus ? `${r.d.node_gpus} GPU · ` : ''}{r.d.node_cpus} CPU · {memory(r.d.node_memory_mb)}
            </Text>
        ),
    },
    {
        id: 'nodes', label: 'Nodes', filter: null, text: () => '', sort: (r) => r.d.nodes,
        cell: (r) => (
            <>
                <Text fontSize="xs" color="var(--color-text)">{r.d.nodes}</Text>
                {(r.d.nodes_free > 0 || r.d.nodes_unavailable > 0) && (
                    <Text fontSize="2xs" color="var(--color-text-muted)" whiteSpace="nowrap">
                        {[r.d.nodes_free && `${r.d.nodes_free} idle`, r.d.nodes_unavailable && `${r.d.nodes_unavailable} unavailable`]
                            .filter(Boolean).join(' · ')}
                    </Text>
                )}
            </>
        ),
    },
    {
        id: 'gpus', label: 'GPUs', filter: null, hint: 'physical GPUs (a MIG GPU counts once)', text: () => '',
        sort: (r) => r.d.gpus || null,
        cell: (r) => <Text fontSize="xs" fontFamily="mono">{r.d.gpus || '—'}</Text>,
    },
    {
        id: 'allocated', label: 'GPUs allocated', filter: null, hint: 'sorted by the share allocated', text: () => '',
        sort: (r) => ratio(sum(r, 'allocated'), sum(r, 'total')),
        cell: (r) => {
            const many = kindsOf(r).length > 1 || r.d.mig;
            return kindsOf(r).length ? (
                <VStack align="stretch" gap={1}>
                    {kindsOf(r).map(k => <Usage key={k.type} label={many ? k.type : undefined} used={k.allocated} total={k.total} />)}
                </VStack>
            ) : '—';
        },
    },
    {
        id: 'free', label: 'Free', filter: null, hint: 'unallocated GPUs (MIG: slices) on nodes that can run jobs', text: () => '',
        sort: (r) => (kindsOf(r).length ? sum(r, 'free') : null),
        cell: (r) => {
            const many = kindsOf(r).length > 1 || r.d.mig;
            return kindsOf(r).length ? (
                <VStack align="start" gap={1}>
                    {kindsOf(r).map(k => <Free key={k.type} k={k} label={many ? k.type : undefined} />)}
                </VStack>
            ) : '—';
        },
    },
    {
        id: 'cpus', label: 'CPUs allocated', filter: null, hint: 'sorted by the share allocated', text: () => '',
        sort: (r) => ratio(r.d.cpus_allocated, r.d.cpus),
        cell: (r) => <Usage used={r.d.cpus_allocated} total={r.d.cpus} />,
    },
    {
        id: 'memory', label: 'Memory allocated', filter: null, hint: 'sorted by the share allocated', text: () => '',
        sort: (r) => ratio(r.d.memory_allocated_mb, r.d.memory_total_mb),
        cell: (r) => <Usage used={r.d.memory_allocated_mb} total={r.d.memory_total_mb} format={memory} />,
    },
];

type Sort = { column: ColumnId; dir: 'asc' | 'desc' } | null;

const GpuTable: React.FC<{ rows: Row[] }> = ({ rows }) => {
    const [filters, setFilters] = React.useState<Partial<Record<ColumnId, string[]>>>({});
    const [sort, setSort] = React.useState<Sort>(null);

    const options = React.useMemo(() => {
        const out: Partial<Record<ColumnId, string[]>> = {};
        for (const c of COLUMNS) {
            if (c.filter) out[c.id] = [...new Set([...rows.map(c.text), ...(filters[c.id] ?? [])])].sort(compare);
        }
        return out;
    }, [rows, filters]);

    const shown = React.useMemo(() => {
        let out = rows.filter(r => COLUMNS.every(c => !filters[c.id]?.length || filters[c.id]!.includes(c.text(r))));
        if (sort) {
            const col = COLUMNS.find(c => c.id === sort.column)!;
            const sign = sort.dir === 'asc' ? 1 : -1;
            out = [...out].sort((a, b) => {
                const [x, y] = [col.sort(a), col.sort(b)];
                // empty values stay last in both directions
                if (x === null || x === '' || y === null || y === '') return compare(x, y);
                return sign * compare(x, y);
            });
        }
        return out;
    }, [rows, filters, sort]);

    const cycle = (column: ColumnId) =>
        setSort(s => (s?.column !== column ? { column, dir: 'asc' } : s.dir === 'asc' ? { column, dir: 'desc' } : null));

    return (
        <Box overflowX="auto">
            <Table.Root size="sm" variant="outline">
                <Table.Header>
                    <Table.Row>
                        {COLUMNS.map(c => (
                            <Table.ColumnHeader
                                key={c.id}
                                aria-sort={sort?.column === c.id ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                            >
                                <HStack gap={1}>
                                    <HStack as="button" gap={1} cursor="pointer" userSelect="none" onClick={() => cycle(c.id)}
                                        title={c.hint ? `Sort by ${c.label.toLowerCase()}: ${c.hint}` : `Sort by ${c.label.toLowerCase()}`}>
                                        <span>{c.label}</span>
                                        {sort?.column === c.id
                                            ? (sort.dir === 'asc' ? <LuArrowUp /> : <LuArrowDown />)
                                            : <Box as="span" color="var(--color-text-muted)" opacity={0.5}><LuArrowUpDown /></Box>}
                                    </HStack>
                                    {c.filter && (
                                        <ColumnFilter
                                            column={c}
                                            value={filters[c.id]}
                                            values={options[c.id] ?? []}
                                            onChange={(v) => setFilters(f => ({ ...f, [c.id]: Array.isArray(v) ? v : [] }))}
                                        />
                                    )}
                                </HStack>
                            </Table.ColumnHeader>
                        ))}
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {shown.map(r => (
                        <Table.Row key={`${r.cluster}/${r.d.type}/${kindsOf(r).map(k => `${k.type}${k.per_node}`).join()}`}>
                            {COLUMNS.map(c => <Table.Cell key={c.id}>{c.cell(r)}</Table.Cell>)}
                        </Table.Row>
                    ))}
                    {shown.length === 0 && (
                        <Table.Row>
                            <Table.Cell colSpan={COLUMNS.length}><Muted>No row matches the filters.</Muted></Table.Cell>
                        </Table.Row>
                    )}
                </Table.Body>
            </Table.Root>
        </Box>
    );
};

/** whole GPUs allocated; MIG GPUs apart (their slices are not whole GPUs) */
const GpuTotal: React.FC<{ rows: GpuDigest[] }> = ({ rows }) => {
    const whole = rows.filter(r => !r.mig).flatMap(r => r.kinds ?? []);
    const mig = rows.filter(r => r.mig);
    const slices = mig.flatMap(r => r.kinds ?? []);
    return (
        <VStack align="stretch" gap={1}>
            <Usage label="GPUs" used={whole.reduce((n, k) => n + k.allocated, 0)} total={whole.reduce((n, k) => n + k.total, 0)} />
            {mig.length > 0 && (
                <Usage
                    label={`MIG slices (${mig.reduce((n, r) => n + r.gpus, 0)} GPUs)`}
                    used={slices.reduce((n, k) => n + k.allocated, 0)}
                    total={slices.reduce((n, k) => n + k.total, 0)}
                />
            )}
        </VStack>
    );
};

const Unavailable: React.FC<{ nodes: (ClusterSinfo['unavailable'][number] & { cluster: string })[] }> = ({ nodes }) => {
    if (!nodes.length) return null;
    return (
        <Box as="details">
            <Box as="summary" cursor="pointer" fontSize="sm" color="var(--color-text)">
                <HStack as="span" display="inline-flex" gap={1}>
                    <LuTriangleAlert color="var(--color-status-failed)" />
                    <span>{nodes.length} nodes cannot run jobs</span>
                </HStack>
            </Box>
            <Box mt={2} maxH="320px" overflowY="auto">
                <Table.Root size="sm" variant="outline">
                    <Table.Header>
                        <Table.Row>
                            {['Cluster', 'Node', 'State', 'Reason', 'Partitions'].map(h => <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>)}
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {nodes.map(n => (
                            <Table.Row key={`${n.cluster}/${n.node}`}>
                                <Table.Cell><Text fontSize="xs">{n.cluster}</Text></Table.Cell>
                                <Table.Cell><Code fontSize="xs">{n.node}</Code></Table.Cell>
                                <Table.Cell><Text fontSize="xs">{n.states.join(' + ').toLowerCase()}</Text></Table.Cell>
                                <Table.Cell><Text fontSize="xs" color="var(--color-text-muted)">{n.reason || '—'}</Text></Table.Cell>
                                <Table.Cell><Text fontSize="xs" fontFamily="mono">{n.partitions.join(', ')}</Text></Table.Cell>
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
            </Box>
        </Box>
    );
};

// ─── A cluster: when it was asked, its totals, Refresh ──────────────

const ClusterTile: React.FC<{ name: string; data?: ClusterSinfo; loading: boolean; error: unknown }> = ({ name, data, loading, error }) => {
    const queryClient = useQueryClient();
    const refresh = useMutation({
        mutationFn: () => refreshClusterSinfo(name),
        onSuccess: (out) => {
            queryClient.setQueryData(sinfoKey(name), { ...out, refreshing: false });
            if (out.error) toaster.create({ title: `${name}: not refreshed`, description: out.error, type: 'warning', closable: true });
        },
        onError: (e) => toaster.create({ title: `${name}: refresh failed`, description: errorMessage(e), type: 'error', closable: true }),
    });
    const when = data?.usage_as_of
        ? `${ago(data.usage_as_of)}${data.version ? ` · Slurm ${data.version}` : ''}`
        : data?.refreshing ? 'asking the cluster…' : 'never asked';
    return (
        <Box id={name} borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" p={3}>
            <HStack justify="space-between" mb={1}>
                <Text fontWeight="semibold" color="var(--color-text)">{name}</Text>
                <Button size="2xs" variant="ghost" loading={refresh.isPending || data?.refreshing} onClick={() => refresh.mutate()} title="Ask the cluster now">
                    <LuRefreshCw />
                </Button>
            </HStack>
            <Text fontSize="2xs" color="var(--color-text-muted)" mb={2}>{when}</Text>
            {loading && <Spinner size="sm" />}
            {!!error && <Text color="var(--color-status-failed)" fontSize="xs">{errorMessage(error)}</Text>}
            {data?.total && (
                <VStack align="stretch" gap={2}>
                    <NodeStates states={data.total.states} unavailable={data.total.unavailable} />
                    {data.gpus && data.gpus.some(r => r.gpus) && <GpuTotal rows={data.gpus} />}
                    <Usage label="CPUs" used={data.total.cpus_allocated} total={data.total.cpus} />
                </VStack>
            )}
        </Box>
    );
};

// ─── Page ───────────────────────────────────────────────────────────

export const ClustersView: React.FC = () => {
    usePageTitle('Clusters');
    const { data: clusters, isLoading, error } = useQuery<SlurmCluster[]>({
        queryKey: ['slurm-clusters'],
        queryFn: getSlurmClusters,
        staleTime: 600_000,
    });
    const infos = useQueries({
        queries: (clusters ?? []).map(c => ({
            queryKey: sinfoKey(c.name),
            queryFn: () => getClusterSinfo(c.name),
            // asked in the background: poll fast for a minute, then every minute while the page is open
            refetchInterval: (q: { state: { data?: ClusterSinfo; dataUpdateCount: number } }) =>
                (q.state.data?.refreshing && q.state.dataUpdateCount < MAX_FAST_POLLS ? POLL_MS : USAGE_POLL_MS),
        })),
    });
    useHashScroll(!!clusters);

    const rows: Row[] = [];
    const down: (ClusterSinfo['unavailable'][number] & { cluster: string })[] = [];
    (clusters ?? []).forEach((c, i) => {
        const data = infos[i]?.data;
        for (const d of data?.gpus ?? []) rows.push({ cluster: c.name, d });
        for (const n of data?.unavailable ?? []) down.push({ ...n, cluster: c.name });
    });
    const waiting = infos.some(q => q.isLoading || q.data?.refreshing);

    return (
        <Box p={6} maxW="1400px">
            <HStack mb={2} gap={3} color="var(--color-text)">
                <LuCpu size={24} />
                <Heading size="lg">Clusters</Heading>
            </HStack>
            <Text mb={4} color="var(--color-text-muted)">
                What is allocated on each cluster, by kind of node: nodes, GPUs (MIG GPUs per slice size), CPUs and
                memory, each node counted once (partitions share nodes). It comes from{' '}
                <Code fontSize="xs">scontrol show nodes --json</Code>, asked at most every 5 minutes while this page is
                open; the refresh button of a cluster asks now.
            </Text>
            {isLoading && <Spinner />}
            {error && <Text color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {clusters && clusters.length === 0 && <Muted>No cluster configured.</Muted>}
            {clusters && clusters.length > 0 && (
                <VStack align="stretch" gap={6}>
                    <SimpleGrid columns={{ base: 1, md: 2, lg: 3, xl: 4 }} gap={3}>
                        {clusters.map((c, i) => (
                            <ClusterTile key={c.name} name={c.name} data={infos[i]?.data} loading={!!infos[i]?.isLoading} error={infos[i]?.error} />
                        ))}
                    </SimpleGrid>
                    <LinkableCard id="gpus" icon={<LuCpu />} title="Nodes by GPU" subtitle={`${rows.length} kinds of node`}>
                        {rows.length
                            ? <GpuTable rows={rows} />
                            : <Muted>{waiting ? 'Asking the clusters…' : 'No cluster answered yet: its refresh button asks it (it needs a connection).'}</Muted>}
                    </LinkableCard>
                    <Unavailable nodes={down} />
                </VStack>
            )}
        </Box>
    );
};

export default ClustersView;
