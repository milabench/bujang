import React from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
    Alert,
    Badge,
    Box,
    Button,
    Card,
    Checkbox,
    Heading,
    HStack,
    IconButton,
    Input,
    Popover,
    Portal,
    Spinner,
    VStack,
    Table,
    Text,
} from '@chakra-ui/react';
import {
    LuArrowDown,
    LuArrowUp,
    LuArrowUpDown,
    LuCircleCheck,
    LuClock,
    LuFilter,
    LuInfo,
    LuPause,
    LuPlay,
    LuRefreshCw,
    LuTrash2,
    LuTriangleAlert,
    LuWorkflow,
    LuX,
} from 'react-icons/lu';
import { useBujangPaths } from '../context';
import { Tooltip } from '../components/tooltip';
import { CLIP, ClipText } from '../components/ClipText';
import { JobImportantStar } from './JobMarks';
import { AgentBadge } from './AgentActivityView';
import { COMPACT_ROWS, NO_JOB_ID, NO_JOB_STATE, NO_JR_JOB_ID } from '../constants';
import type { AgentTag, PersitedJobInfo, SlurmJob } from '../types';
import { groupColorPalette, statusPalette, statusRank, useGroupColors } from '../jobStatus';

/** One row of the jobs table: a job in squeue, a job folder, or both (same jr job id) */
export interface JobRow {
    key: string;
    /** in squeue now: its state is live */
    active: boolean;
    /** has a job folder in the local cache (marks, groups, rerun) */
    persisted: boolean;
    jobId: string;
    jrJobId: string | null;
    name: string;
    status: string;
    cluster: string;
    partition: string;
    user: string;
    timeLimit: string;
    /** minutes, for sorting */
    timeLimitMin: number | null;
    agent?: AgentTag | null;
    important: boolean;
    groups: string[];
    pipeline?: { run_id: string; name: string } | null;
    /** seconds since the job folder last changed */
    freshness: number | null;
    /** epoch seconds; null when unknown. squeue's start/end of a pending/running job are forecasts: see runtimeOf */
    submitted: number | null;
    started: number | null;
    ended: number | null;
}

/** a slurm time (epoch seconds): 0 or unset means none */
const epoch = (v: { number?: number; set?: boolean } | number | null | undefined): number | null => {
    const n = typeof v === 'number' ? v : v && v.set !== false ? v.number : undefined;
    return n && n > 0 ? n : null;
};

/** squeue reasons of a held job (submitted with --hold, waits for `scontrol release`) */
const HELD_REASONS = ['JobHeldUser', 'JobHeldAdmin'];

/** PENDING shown as HELD when the job waits for a release, not for resources */
const withHeld = (status: string, job: Partial<SlurmJob> & { hold?: boolean }): string =>
    status.toUpperCase() === 'PENDING' && (job.hold || HELD_REASONS.includes(job.state_reason ?? ''))
        ? 'HELD'
        : status;

export const fromActive = (job: SlurmJob): JobRow => {
    const status = withHeld(job.job_state?.[0] || NO_JOB_STATE, job);
    const limit = typeof job.time_limit === 'string' ? null : job.time_limit?.number ?? null;
    return {
        key: `active-${job.cluster ?? ''}-${job.job_id}`,
        active: true,
        persisted: false,
        jobId: job.job_id || NO_JOB_ID,
        jrJobId: job.jr_job_id || null,
        name: job.name || 'N/A',
        status,
        cluster: job.cluster || 'mila',
        partition: job.partition || 'N/A',
        user: job.user_name || 'N/A',
        timeLimit: typeof job.time_limit === 'string' ? job.time_limit : limit ? `${limit}min` : 'N/A',
        timeLimitMin: limit,
        agent: job.agent,
        important: false,
        groups: [],
        pipeline: null,
        freshness: null,
        submitted: epoch(job.submit_time),
        started: epoch(job.start_time),
        ended: epoch(job.end_time),
    };
};

export const fromPersisted = (p: PersitedJobInfo): JobRow => {
    const job = p.info;
    const acc = p.acc;
    // accounting data when available, else the info of the submission
    let limit: number | null = null;
    let timeLimit = 'N/A';
    if (acc?.time?.limit?.number) {
        limit = acc.time.limit.number;
        timeLimit = `${limit}min`;
    } else if (typeof job.time_limit === 'string') {
        timeLimit = job.time_limit;
    } else if (job.time_limit?.number) {
        limit = job.time_limit.number;
        timeLimit = `${limit}min`;
    }
    return {
        key: `persisted-${p.name}`,
        active: false,
        persisted: true,
        jobId: acc?.job_id?.toString() || job.job_id || '-',
        jrJobId: p.name,
        name: p.label || acc?.name || job.name || job.job_name || 'Persisted Job',
        status: acc?.state?.current?.[0] || withHeld(job.job_state?.[0] || 'PENDING', job),
        cluster: p.cluster || 'mila',
        partition: acc?.partition || job.partition || 'N/A',
        user: acc?.user || job.user_name || job.user || 'N/A',
        timeLimit,
        timeLimitMin: limit,
        agent: p.agent,
        important: !!p.important,
        groups: p.groups || [],
        pipeline: p.pipeline,
        freshness: p.freshness,
        submitted: epoch(acc?.time?.submission) ?? epoch(job.submit_time),
        started: epoch(acc?.time?.start) ?? epoch(job.start_time),
        ended: epoch(acc?.time?.end) ?? epoch(job.end_time),
    };
};

/** One row per job: the squeue state wins, the job folder brings its marks, groups and pipeline */
export const mergeRows = (active: SlurmJob[], persisted: PersitedJobInfo[]): JobRow[] => {
    const byJr = new Map<string, JobRow>();
    for (const p of persisted) byJr.set(p.name, fromPersisted(p));
    const live: JobRow[] = [];
    for (const job of active) {
        const row = fromActive(job);
        const folder = row.jrJobId ? byJr.get(row.jrJobId) : undefined;
        if (folder && row.jrJobId) {
            byJr.delete(row.jrJobId);
            live.push({
                ...folder,
                key: row.key,
                active: true,
                jobId: row.jobId,
                status: row.status,
                agent: row.agent ?? folder.agent,
                // squeue's times are live; the folder's when squeue has none
                submitted: row.submitted ?? folder.submitted,
                started: row.started ?? folder.started,
                ended: row.ended,
            });
        } else {
            live.push(row);
        }
    }
    // active first, then the job folders in the order of the server
    return [...live, ...byJr.values()];
};

/** the icon of a state, in the color of its badge */
const getStatusIcon = (status: string) => {
    const icon = (() => {
        switch (status?.toLowerCase()) {
            case 'running':
            case 'r':
            case 'completed':
            case 'cd':
                return <LuCircleCheck />;
            case 'pending':
            case 'pd':
                return <LuClock />;
            case 'held':
                return <LuPause />;
            case 'failed':
            case 'f':
                return <LuTriangleAlert />;
            default:
                return <LuInfo />;
        }
    })();
    return (
        <Box as="span" display="inline-flex" color={`${statusPalette(status)}.fg`}>
            {icon}
        </Box>
    );
};

const isLive = (status: string) => ['running', 'pending', 'held', 'r', 'pd'].includes(status.toLowerCase());
/** still in slurm's hands (not only running/pending): rerunning it now would duplicate it */
const UNFINISHED = ['running', 'pending', 'held', 'r', 'pd', 'configuring', 'cf', 'completing', 'cg', 'suspended', 's',
                    'requeued', 'rq', 'requeue_hold', 'rh', 'requeue_fed', 'rf', 'resizing', 'rs', 'stage_out', 'so', 'signaling', 'si'];
const isFinal = (status: string) => !UNFINISHED.includes(status.toLowerCase());

const hexToRgb = (hex: string): [number, number, number] => {
    const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
    return result ? [parseInt(result[1], 16), parseInt(result[2], 16), parseInt(result[3], 16)] : [72, 187, 120];
};

/** green (fresh) to brown (two weeks old) */
const freshnessColor = (seconds: number) => {
    const css = getComputedStyle(document.documentElement);
    const green = css.getPropertyValue('--color-freshness-good').trim() || '#48bb78';
    const brown = css.getPropertyValue('--color-freshness-stale').trim() || '#7b341e';
    const ratio = Math.min(seconds / (14 * 24 * 60 * 60), 1);
    if (ratio <= 0) return green;
    if (ratio >= 1) return brown;
    const [g, b] = [hexToRgb(green), hexToRgb(brown)];
    const mix = (i: number) => Math.round(g[i] + (b[i] - g[i]) * ratio);
    return `rgb(${mix(0)}, ${mix(1)}, ${mix(2)})`;
};

const formatAge = (seconds: number) => {
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0) return `${days}d ${hours}h ${minutes}m ago`;
    if (hours > 0) return `${hours}h ${minutes}m ago`;
    return `${minutes}m ago`;
};

const WAITING = ['pending', 'pd', 'held', 'configuring', 'cf'];
const isWaiting = (status: string) => WAITING.includes(status.toLowerCase());

/** seconds the job ran so far: up to now while it runs, 0 before it starts (pending, held, cancelled while waiting) */
const runtimeOf = (r: JobRow): number | null => {
    // a pending job's start_time (squeue) is slurm's estimate of when it will start, not a start
    if (r.started === null || isWaiting(r.status)) return 0;
    const now = Date.now() / 1000;
    // a running job's end_time (squeue, and the submission snapshot) is its start + time limit, a forecast:
    // only a finished job's end is an end
    const end = isFinal(r.status) ? r.ended : now;
    return end === null ? null : Math.max(0, Math.min(end, now) - r.started);
};

const formatDuration = (seconds: number) => {
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0) return `${days}d ${hours}h`;
    if (hours > 0) return `${hours}h ${minutes}m`;
    if (minutes > 0) return `${minutes}m ${Math.floor(seconds % 60)}s`;
    return `${Math.floor(seconds)}s`;
};

const pad = (n: number) => String(n).padStart(2, '0');
/** MM-DD HH:MM in local time (the year on hover) */
const formatSubmit = (seconds: number) => {
    const d = new Date(seconds * 1000);
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

// --- header: filters | sort ----------------------------------------------------------------------

type ColumnId = 'jobId' | 'pipeline' | 'name' | 'status' | 'cluster' | 'partition' | 'user' | 'submitted' | 'runtime' | 'time';

interface Column {
    id: ColumnId;
    label: string;
    /** 'values': tick any of the values in the rows; 'text': a substring */
    filter: 'text' | 'values' | null;
    /** 'values' filter: a fixed list of choices, in this order, shown even when no row has them */
    choices?: string[];
    /** what the filter looks at */
    text: (r: JobRow) => string;
    sort: (r: JobRow) => string | number | null;
    /** shown in the header in place of the label, without sort nor filter (the label is its tooltip) */
    icon?: React.ReactNode;
    /** hidden on small screens (below this breakpoint) */
    hideBelow?: typeof SMALL_SCREEN;
}

/** below it (1536px: the side panel takes ~220px), the columns that matter less (partition, user, time) are hidden */
const SMALL_SCREEN = '2xl' as const;

/** the job id shown: the random part of the bujang job id (<job name>_<8 hex>), else the Slurm id */
const shortJobId = (r: JobRow): string => {
    const match = r.jrJobId?.match(/_([0-9a-f]{8})$/);
    if (match) return match[1];
    return r.jrJobId || r.jobId;
};

const jobIdTitle = (r: JobRow): string =>
    [r.jrJobId && `bujang ${r.jrJobId}`, r.jobId && r.jobId !== NO_JOB_ID && `Slurm ${r.jobId}`].filter(Boolean).join('\n');

/**
 * every state a job can show: slurm's job states (squeue/sacct), plus HELD (a PENDING job on hold),
 * the most common first so they are found without scrolling
 */
const JOB_STATES = [
    // common
    'RUNNING', 'PENDING', 'COMPLETED', 'FAILED', 'CANCELLED', 'TIMEOUT', 'HELD', 'OUT_OF_MEMORY',
    // occasional
    'COMPLETING', 'CONFIGURING', 'PREEMPTED', 'NODE_FAIL', 'REQUEUED', 'SUSPENDED',
    // rare
    'BOOT_FAIL', 'DEADLINE', 'STOPPED', 'SIGNALING', 'STAGE_OUT', 'RESIZING', 'REVOKED', 'SPECIAL_EXIT',
];

const COLUMNS: Column[] = [
    {
        id: 'jobId',
        label: 'Job ID',
        filter: 'text',
        // the filter finds a job by its bujang id or its Slurm id
        text: (r) => [r.jrJobId ?? '', r.jobId].join(' '),
        sort: (r) => (Number.isFinite(+r.jobId) ? +r.jobId : r.jrJobId ?? r.jobId),
    },
    {
        id: 'pipeline',
        label: 'Pipeline',
        // a narrow column: the icon only, no sort nor filter in the header
        icon: <LuWorkflow />,
        filter: null,
        text: (r) => (r.pipeline ? `${r.pipeline.name} ${r.pipeline.run_id}` : ''),
        // the jobs outside a pipeline last
        sort: (r) => r.pipeline?.run_id ?? null,
    },
    {
        id: 'name',
        label: 'Name',
        filter: 'text',
        text: (r) => [r.name, ...r.groups].join(' '),
        sort: (r) => r.name,
    },
    {
        id: 'status',
        label: 'Status',
        filter: 'values',
        choices: JOB_STATES,
        text: (r) => r.status,
        // by kind (running, waiting, failed, cancelled, completed), then by name inside a kind
        sort: (r) => `${statusRank(r.status)} ${r.status}`,
    },
    { id: 'cluster', label: 'Cluster', filter: 'values', text: (r) => r.cluster, sort: (r) => r.cluster },
    { id: 'partition', label: 'Partition', filter: 'values', text: (r) => r.partition, sort: (r) => r.partition, hideBelow: SMALL_SCREEN },
    { id: 'user', label: 'User', filter: 'text', text: (r) => r.user, sort: (r) => r.user, hideBelow: SMALL_SCREEN },
    { id: 'submitted', label: 'Submitted', filter: null, text: (r) => (r.submitted ? formatSubmit(r.submitted) : ''), sort: (r) => r.submitted },
    { id: 'runtime', label: 'Runtime', filter: null, text: (r) => { const t = runtimeOf(r); return t === null ? '' : formatDuration(t); }, sort: runtimeOf },
    { id: 'time', label: 'Limit', filter: null, text: (r) => r.timeLimit, sort: (r) => r.timeLimitMin, hideBelow: SMALL_SCREEN },
];

type Sort = { column: ColumnId; dir: 'asc' | 'desc' } | null;
/** a substring for the text columns, the ticked values for the others */
type Filters = Partial<Record<ColumnId, string | string[]>>;

const isSet = (f: string | string[] | undefined) => (Array.isArray(f) ? f.length > 0 : !!f);

const FILTER_PREFIX = 'f.';
const SORT_PARAM = 'sort';

const readFilters = (params: URLSearchParams): Filters => {
    const out: Filters = {};
    for (const c of COLUMNS) {
        if (c.filter === 'text') {
            const value = params.get(FILTER_PREFIX + c.id);
            if (value) out[c.id] = value;
        } else if (c.filter === 'values') {
            const values = params.getAll(FILTER_PREFIX + c.id);
            if (values.length) out[c.id] = values;
        }
    }
    return out;
};

/** ?sort=time (ascending), ?sort=-time (descending) */
const readSort = (params: URLSearchParams): Sort => {
    const raw = params.get(SORT_PARAM);
    if (!raw) return null;
    const desc = raw.startsWith('-');
    const column = (desc ? raw.slice(1) : raw) as ColumnId;
    return COLUMNS.some((c) => c.id === column) ? { column, dir: desc ? 'desc' : 'asc' } : null;
};

/** The funnel of a column header: a small popover with the filter of the column (also used by the Clusters page) */
export const ColumnFilter: React.FC<{
    column: Pick<Column, 'label' | 'filter'>;
    value: string | string[] | undefined;
    values: string[];
    onChange: (value: string | string[]) => void;
}> = ({ column, value, values, onChange }) => {
    const on = isSet(value);
    const ticked = Array.isArray(value) ? value : [];
    // a ticked value that is no longer in the rows stays visible, to untick it
    const choices = [...values, ...ticked.filter((v) => !values.includes(v))];
    const label = column.label.toLowerCase();
    return (
        <Popover.Root positioning={{ placement: 'bottom-start' }} lazyMount>
            <Popover.Trigger asChild>
                <IconButton
                    aria-label={`Filter by ${label}`}
                    title={on ? `Filtered by ${label}` : `Filter by ${label}`}
                    size="2xs"
                    variant={on ? 'solid' : 'ghost'}
                    bg={on ? 'var(--color-primary)' : undefined}
                    color={on ? 'var(--color-primary-text)' : 'var(--color-text-muted)'}
                    minW="18px"
                    h="18px"
                    onClick={(e) => e.stopPropagation()}
                >
                    <LuFilter />
                </IconButton>
            </Popover.Trigger>
            <Portal>
                <Popover.Positioner>
                    <Popover.Content
                        w="auto"
                        minW="180px"
                        maxW="280px"
                        bg="var(--color-bg-card)"
                        borderWidth="1px"
                        borderColor="var(--color-border)"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <Popover.Body p={3}>
                            {column.filter === 'text' ? (
                                <Input
                                    size="sm"
                                    autoFocus
                                    placeholder={`${column.label} contains…`}
                                    value={typeof value === 'string' ? value : ''}
                                    onChange={(e) => onChange(e.target.value)}
                                    aria-label={`Filter by ${label}`}
                                />
                            ) : (
                                <VStack align="stretch" gap={1.5} maxH="260px" overflowY="auto">
                                    {choices.map((v) => (
                                        <Checkbox.Root
                                            key={v}
                                            size="sm"
                                            checked={ticked.includes(v)}
                                            onCheckedChange={(e) =>
                                                onChange(e.checked ? [...ticked, v] : ticked.filter((t) => t !== v))
                                            }
                                        >
                                            <Checkbox.HiddenInput />
                                            <Checkbox.Control />
                                            <Checkbox.Label color="var(--color-text)" fontSize="sm">
                                                {v}
                                            </Checkbox.Label>
                                        </Checkbox.Root>
                                    ))}
                                </VStack>
                            )}
                            {on && (
                                <Button size="xs" variant="ghost" mt={2} color="var(--color-text-muted)" onClick={() => onChange(column.filter === 'text' ? '' : [])}>
                                    Clear
                                </Button>
                            )}
                        </Popover.Body>
                    </Popover.Content>
                </Popover.Positioner>
            </Portal>
        </Popover.Root>
    );
};

export const compare = (a: string | number | null, b: string | number | null): number => {
    if (a === b) return 0;
    if (a === null || a === '') return 1; // empty last, whatever the direction
    if (b === null || b === '') return -1;
    if (typeof a === 'number' && typeof b === 'number') return a - b;
    return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
};

const headerCell = { fontWeight: 'semibold', color: 'var(--color-text)', fontSize: 'sm' } as const;

interface JobsTableProps {
    title: string;
    rows: JobRow[];
    /** before the organizer filters: "3 of 12 jobs" */
    total: number;
    loading: boolean;
    error?: { message?: string } | null;
    empty: string;
    emptyHint: string;
    /** caps the rows' height; without it they fill the card (give the card a height, e.g. flex: 1) */
    maxH?: string;
    onCancel: (jobId: string) => void;
    onRelease: (jobId: string) => void;
    onRerun: (jrJobId: string) => void;
    onGroup: (group: string) => void;
    /** quick filters (important, organizers), in the header next to the title */
    quickFilters?: React.ReactNode;
}

export const JobsTable: React.FC<JobsTableProps & { cardProps?: React.ComponentProps<typeof Card.Root> }> = ({
    title,
    rows,
    total,
    loading,
    error,
    empty,
    emptyHint,
    maxH,
    onCancel,
    onRelease,
    onRerun,
    onGroup,
    quickFilters,
    cardProps,
}) => {
    const paths = useBujangPaths();
    // in the URL (?f.status=RUNNING&f.status=PENDING&f.name=train&sort=-time): back from a job brings
    // them back; the split tables share them
    const [params, setParams] = useSearchParams();
    const filters = React.useMemo(() => readFilters(params), [params]);
    const sort = React.useMemo(() => readSort(params), [params]);
    const update = (change: (next: URLSearchParams) => void) =>
        setParams(
            (prev) => {
                const next = new URLSearchParams(prev);
                change(next);
                return next;
            },
            { replace: true },
        );

    const options = React.useMemo(() => {
        const out: Partial<Record<ColumnId, string[]>> = {};
        for (const c of COLUMNS) {
            if (c.filter !== 'values') continue;
            // the ticked values too: a filter from the URL that matches no row can still be unticked
            const ticked = filters[c.id];
            const seen = [...new Set([...rows.map(c.text), ...(Array.isArray(ticked) ? ticked : [])])];
            const fixed = c.choices ?? [];
            // a value outside the fixed list (a state slurm added, '-') still shows, after it
            out[c.id] = [...fixed, ...seen.filter((v) => !fixed.includes(v)).sort(compare)];
        }
        return out;
    }, [rows, filters]);

    const shown = React.useMemo(() => {
        const active = COLUMNS.filter((c) => isSet(filters[c.id]));
        let out = rows.filter((r) =>
            active.every((c) => {
                const want = filters[c.id]!;
                const value = c.text(r);
                return Array.isArray(want) ? want.includes(value) : value.toLowerCase().includes(want.toLowerCase());
            }),
        );
        if (sort) {
            const col = COLUMNS.find((c) => c.id === sort.column)!;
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

    const filtering = Object.values(filters).some(isSet);
    const cycleSort = (column: ColumnId) =>
        update((next) => {
            const s = readSort(next);
            const to: Sort = s?.column !== column ? { column, dir: 'asc' } : s.dir === 'asc' ? { column, dir: 'desc' } : null;
            if (to) next.set(SORT_PARAM, `${to.dir === 'desc' ? '-' : ''}${to.column}`);
            else next.delete(SORT_PARAM);
        });
    const setFilter = (column: ColumnId, value: string | string[]) =>
        update((next) => {
            next.delete(FILTER_PREFIX + column);
            for (const v of Array.isArray(value) ? value : value ? [value] : []) next.append(FILTER_PREFIX + column, v);
        });
    const clearFilters = () => update((next) => COLUMNS.forEach((c) => next.delete(FILTER_PREFIX + c.id)));
    const narrowed = filtering || shown.length !== total;
    const count = `${narrowed ? `${shown.length} of ${total}` : shown.length} ${total === 1 ? 'job' : 'jobs'}`;

    return (
        <Card.Root
            bg="var(--color-bg-card)"
            borderWidth="1px"
            borderColor="var(--color-border)"
            borderRadius="lg"
            boxShadow="sm"
            overflow="hidden"
            padding="10px"
            {...cardProps}
        >
            <Card.Header bg="var(--color-bg-header)" borderBottomWidth="1px" borderBottomColor="var(--color-border)" py={4} px={6}>
                <HStack justify="space-between" align="center" gap={4} flexWrap="wrap">
                    <HStack gap={4} flexWrap="wrap">
                        <Heading size="md" fontWeight="semibold" color="var(--color-text)">
                            {title}
                        </Heading>
                        {quickFilters}
                    </HStack>
                    <Badge variant="subtle" fontSize="xs" px={2} py={1}>
                        {count}
                    </Badge>
                </HStack>
            </Card.Header>
            <Card.Body p={0} flex="1" minH={0} display="flex" flexDirection="column">
                {error ? (
                    <Alert.Root status="error">
                        <Alert.Indicator />
                        <Alert.Content>
                            <Alert.Title>Error loading {title.toLowerCase()}!</Alert.Title>
                            <Alert.Description>{error.message || `Failed to load ${title.toLowerCase()}`}</Alert.Description>
                        </Alert.Content>
                    </Alert.Root>
                ) : loading ? (
                    <Box textAlign="center" py={12}>
                        <Spinner size="lg" color="var(--color-primary)" />
                        <Text mt={4} color="var(--color-text-muted)" fontSize="sm">
                            Loading {title.toLowerCase()}...
                        </Text>
                    </Box>
                ) : rows.length === 0 ? (
                    <Box textAlign="center" py={12}>
                        <Text color="var(--color-text-muted)" fontSize="md">
                            {empty}
                        </Text>
                        <Text color="var(--color-text-muted)" fontSize="sm" mt={2}>
                            {emptyHint}
                        </Text>
                    </Box>
                ) : (
                    <Table.ScrollArea maxH={maxH} flex="1" minH={0} overflowY="auto">
                        <Table.Root variant="line" size="sm" stickyHeader css={COMPACT_ROWS}>
                            <Table.Header bg="var(--color-bg-header)">
                                {/* the name sorts (again to reverse, a third time for the default order), the funnel filters */}
                                <Table.Row>
                                    {COLUMNS.map((c, i) => (
                                        <Table.ColumnHeader
                                            key={c.id}
                                            {...headerCell}
                                            py={2}
                                            pl={i === 0 ? { base: 3, [SMALL_SCREEN]: 5 } : { base: 2, [SMALL_SCREEN]: 3 }}
                                            pr={c.icon ? 2 : { base: 2, [SMALL_SCREEN]: 3 }}
                                            hideBelow={c.hideBelow}
                                            aria-sort={sort?.column === c.id ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                                        >
                                            {c.icon ? (
                                                <Box as="span" display="inline-flex" title={c.label} aria-label={c.label}>
                                                    {c.icon}
                                                </Box>
                                            ) : (
                                            <HStack gap={1}>
                                                <HStack
                                                    as="button"
                                                    gap={1}
                                                    cursor="pointer"
                                                    userSelect="none"
                                                    onClick={() => cycleSort(c.id)}
                                                    title={`Sort by ${c.label.toLowerCase()}`}
                                                >
                                                    <span>{c.label}</span>
                                                    {sort?.column === c.id ? (
                                                        sort.dir === 'asc' ? <LuArrowUp /> : <LuArrowDown />
                                                    ) : (
                                                        <Box as="span" color="var(--color-text-muted)" opacity={0.5}>
                                                            <LuArrowUpDown />
                                                        </Box>
                                                    )}
                                                </HStack>
                                                {c.filter && (
                                                    <ColumnFilter
                                                        column={c}
                                                        value={filters[c.id]}
                                                        values={options[c.id] ?? []}
                                                        onChange={(v) => setFilter(c.id, v)}
                                                    />
                                                )}
                                            </HStack>
                                            )}
                                        </Table.ColumnHeader>
                                    ))}
                                    <Table.ColumnHeader {...headerCell} py={2} px={{ base: 2, [SMALL_SCREEN]: 3 }}>
                                        <HStack gap={1}>
                                            <span>Actions</span>
                                            {filtering && (
                                                <IconButton
                                                    aria-label="Clear the column filters"
                                                    title="Clear the column filters"
                                                    size="2xs"
                                                    variant="ghost"
                                                    minW="18px"
                                                    h="18px"
                                                    onClick={clearFilters}
                                                >
                                                    <LuX />
                                                </IconButton>
                                            )}
                                        </HStack>
                                    </Table.ColumnHeader>
                                </Table.Row>
                            </Table.Header>
                            <Table.Body>
                                {shown.length === 0 && (
                                    <Table.Row>
                                        <Table.Cell colSpan={COLUMNS.length + 1} textAlign="center" py={6}>
                                            <Text color="var(--color-text-muted)" fontSize="sm">
                                                No job matches the column filters
                                            </Text>
                                        </Table.Cell>
                                    </Table.Row>
                                )}
                                {shown.map((row, index) => (
                                    <JobRowView
                                        key={row.key}
                                        row={row}
                                        striped={index % 2 === 1}
                                        logsPath={paths.jobLogs(row.jobId, row.jrJobId || NO_JR_JOB_ID)}
                                        pipelinePath={row.pipeline ? paths.pipelineDetails(row.pipeline.name, row.pipeline.run_id) : null}
                                        onCancel={onCancel}
                                        onRelease={onRelease}
                                        onRerun={onRerun}
                                        onGroup={onGroup}
                                    />
                                ))}
                            </Table.Body>
                        </Table.Root>
                    </Table.ScrollArea>
                )}
            </Card.Body>
        </Card.Root>
    );
};

const JobRowView: React.FC<{
    row: JobRow;
    striped: boolean;
    logsPath: string;
    pipelinePath: string | null;
    onCancel: (jobId: string) => void;
    onRelease: (jobId: string) => void;
    onRerun: (jrJobId: string) => void;
    onGroup: (group: string) => void;
}> = ({ row, striped, logsPath, pipelinePath, onCancel, onRelease, onRerun, onGroup }) => {
    const groupColors = useGroupColors();
    return (
    <Table.Row _hover={{ bg: 'var(--color-bg-hover)' }} bg={striped ? 'var(--color-bg-stripe)' : 'transparent'}>
        <Table.Cell pl={{ base: 3, [SMALL_SCREEN]: 5 }} pr={{ base: 2, [SMALL_SCREEN]: 3 }}>
            <HStack gap={2}>
                {/* first thing of the row: the important jobs stand out */}
                {row.persisted && row.jrJobId && <JobImportantStar jrJobId={row.jrJobId} important={row.important} />}
                {row.freshness !== null && (
                    <Tooltip positioning={{ placement: 'top', offset: { mainAxis: 8 } }} content={formatAge(row.freshness)}>
                        <Box
                            width="12px"
                            height="12px"
                            backgroundColor={freshnessColor(row.freshness)}
                            borderRadius="2px"
                            cursor="pointer"
                            border="1px solid"
                            borderColor="var(--color-border)"
                        />
                    </Tooltip>
                )}
                {/* the slot is kept without an agent: the job ids stay aligned */}
                <Box as="span" display="inline-flex" w="1em" flexShrink={0}>
                    <AgentBadge tag={row.agent} />
                </Box>
                {/* the random part of the bujang id (the full id and the Slurm id on hover) */}
                <ClipText
                    text={shortJobId(row)}
                    title={jobIdTitle(row)}
                    maxW={CLIP.short}
                    fontFamily="mono"
                    fontWeight="semibold"
                    color="var(--color-text)"
                />
            </HStack>
        </Table.Cell>
        {/* names shrink with the window, then are clipped (the full text on hover): a long one never
            pushes the table past the screen */}
        {/* a step of a pipeline: its icon opens the run */}
        <Table.Cell pr={2}>
            {row.pipeline && pipelinePath && (
                <Tooltip content={`Open the run ${row.pipeline.run_id} of the pipeline ${row.pipeline.name}`} showArrow>
                    <Link to={pipelinePath} aria-label={`Pipeline run ${row.pipeline.run_id}`}>
                        <Box as="span" display="inline-flex" color="var(--color-link, var(--color-primary))">
                            <LuWorkflow />
                        </Box>
                    </Link>
                </Tooltip>
            )}
        </Table.Cell>
        <Table.Cell>
            <HStack gap={2} flexWrap="nowrap" maxW={CLIP.name} minW={0}>
                {/* the name opens the logs (away from cancel at the end of the row: no misclick) */}
                <Link
                    to={logsPath}
                    title={`View Logs: ${row.name}`}
                    style={{ minWidth: 0, flex: '0 1 auto', overflow: 'hidden' }}
                >
                    <ClipText
                        text={row.name}
                        maxW="100%"
                        color="var(--color-text)"
                        _hover={{ textDecoration: 'underline', color: 'var(--color-link, var(--color-primary))' }}
                    />
                </Link>
                {row.groups.map((g) => (
                    <Badge
                        key={g}
                        size="sm"
                        variant="subtle"
                        colorPalette={groupColorPalette(g, groupColors)}
                        cursor="pointer"
                        flexShrink={0}
                        title={`Only the jobs of the group ${g}`}
                        onClick={() => onGroup(g)}
                        maxW={CLIP.badge}
                    >
                        <ClipText text={g} maxW="100%" />
                    </Badge>
                ))}
            </HStack>
        </Table.Cell>
        <Table.Cell>
            <HStack gap={2}>
                {getStatusIcon(row.status)}
                <Badge colorPalette={statusPalette(row.status)}>{row.status}</Badge>
            </HStack>
        </Table.Cell>
        <Table.Cell>
            <ClipText text={row.cluster} maxW={CLIP.short} color="var(--color-text)" fontSize="sm" />
        </Table.Cell>
        <Table.Cell hideBelow={SMALL_SCREEN}>
            <ClipText text={row.partition} maxW={CLIP.short} color="var(--color-text)" />
        </Table.Cell>
        <Table.Cell hideBelow={SMALL_SCREEN}>
            <ClipText text={row.user} maxW={CLIP.short} color="var(--color-text)" />
        </Table.Cell>
        <Table.Cell>
            <Text color="var(--color-text)" whiteSpace="nowrap" title={row.submitted ? new Date(row.submitted * 1000).toLocaleString() : undefined}>
                {row.submitted ? formatSubmit(row.submitted) : '-'}
            </Text>
        </Table.Cell>
        <Table.Cell>
            <RuntimeText row={row} />
        </Table.Cell>
        <Table.Cell hideBelow={SMALL_SCREEN}>
            <Text color="var(--color-text)">{row.timeLimit}</Text>
        </Table.Cell>
        <Table.Cell>
            <HStack gap={2}>
                {row.persisted && row.jrJobId && isFinal(row.status) && (
                    <Tooltip positioning={{ placement: 'top', offset: { mainAxis: 8 } }} content="Rerun Job">
                        <IconButton aria-label="Rerun job" size="xs" variant="ghost" colorScheme="blue" onClick={() => onRerun(row.jrJobId!)}>
                            <LuRefreshCw />
                        </IconButton>
                    </Tooltip>
                )}
                {row.active && row.status.toUpperCase() === 'HELD' && row.jobId !== NO_JOB_ID && (
                    <Tooltip positioning={{ placement: 'top', offset: { mainAxis: 8 } }} content="Release Job (scontrol release)">
                        <IconButton aria-label="Release job" size="xs" variant="ghost" colorScheme="orange" onClick={() => onRelease(row.jobId)}>
                            <LuPlay />
                        </IconButton>
                    </Tooltip>
                )}
                {row.active && isLive(row.status) && row.jobId !== NO_JOB_ID && (
                    <Tooltip positioning={{ placement: 'top', offset: { mainAxis: 8 } }} content="Cancel Job">
                        <IconButton aria-label="Cancel job" size="xs" variant="ghost" colorScheme="red" onClick={() => onCancel(row.jobId)}>
                            <LuTrash2 />
                        </IconButton>
                    </Tooltip>
                )}
            </HStack>
        </Table.Cell>
    </Table.Row>
    );
};

/** the runtime of a job; a running one ticks every 30 s */
const RuntimeText: React.FC<{ row: JobRow }> = ({ row }) => {
    const ticking = row.started !== null && !isFinal(row.status) && !isWaiting(row.status);
    const [, tick] = React.useState(0);
    React.useEffect(() => {
        if (!ticking) return;
        const id = window.setInterval(() => tick((n) => n + 1), 30_000);
        return () => window.clearInterval(id);
    }, [ticking]);
    const seconds = runtimeOf(row);
    const title = row.started && !isWaiting(row.status) ? `Started ${new Date(row.started * 1000).toLocaleString()}` : undefined;
    return (
        <Text color="var(--color-text)" whiteSpace="nowrap" title={title}>
            {seconds === null ? '-' : formatDuration(seconds)}
        </Text>
    );
};
