/** The panels of a job's Overview layout: the log view and the charts, and the bar saying where the layout comes from. */
import React, { createContext, useContext, useEffect, useMemo, useState } from 'react';
import { Alert, Badge, Box, Button, Card, Code, Dialog, Flex, HStack, Input, NativeSelect, Spinner, Table, Text, VStack, Wrap } from '@chakra-ui/react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { LuArrowDown, LuArrowLeft, LuArrowRight, LuArrowUp, LuChevronDown, LuChevronRight, LuColumns2, LuDownload, LuExternalLink, LuFile, LuFolder, LuPlus, LuSettings, LuX } from 'react-icons/lu';
import { getJobArtifacts, getJobDataRows, jobArtifactUrl } from '../api';
import type { ApiError, ColumnsPanel, JobArtifacts, JobData, JobOverviewLayout, OverviewBlock, OverviewLayout, OverviewPanel, StatName, StatsMetric } from '../types';
import { MonacoEditor } from '../components/MonacoEditor';
import { formatSize } from './JobArtifacts';
import {
    FILE_FIELDS,
    ROW_LIMIT,
    SkipInput,
    VegaChart,
    buildSpec,
    builderOfPanel,
    filesWithEvent,
    guessBuilder,
    mergeFields,
    panelEvents,
    panelFiles,
    skipFirst,
    specFields,
} from './dataCharts';

/** Log rows fetched for a log panel */
const LOG_LIMIT = 5000;
const cardProps = { bg: 'var(--color-bg-card)', border: '1px solid', borderColor: 'var(--color-border)' } as const;

const splitFiles = (files?: string) => {
    const list = (files || '').split(',').map((f) => f.trim()).filter(Boolean);
    return list.length ? list : undefined;
};

/** The panels read the files of one rank only */
const OneRank = createContext(false);

/** The files a panel asks the rows of: those of its patterns (all: undefined), of the picked rank when there is one */
const useQueryFiles = (files: JobData['files'], patterns?: string): string[] | undefined => {
    const oneRank = useContext(OneRank);
    return useMemo(() => {
        if (!oneRank) return splitFiles(patterns);
        const paths = panelFiles(files, patterns).map((f) => f.path);
        return paths.length ? paths : ['-']; // no file: not all of them
    }, [oneRank, files, patterns]);
};

const levelColor = (level: string) => {
    if (/^(error|critical|fatal)$/i.test(level)) return 'var(--color-status-failed)';
    if (/^warn/i.test(level)) return 'var(--color-status-pending)';
    if (/^debug$/i.test(level)) return 'var(--color-text-muted)';
    return 'var(--color-text)';
};

const clock = (time: unknown) => {
    if (typeof time !== 'number') return '';
    const d = new Date(time * 1000);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour12: false });
};

type ChartBlock = Extract<OverviewBlock, { kind: 'chart' }>;

/** What can be done with a block of the layout; the moves are absent where they lead nowhere */
interface BlockActions {
    editing: boolean;
    onMove: (by: number) => void;
    onRemove: () => void;
    /** to the column on the left / right */
    onShift?: (by: number) => void;
    /** put the block in the first of two columns */
    onSplit?: () => void;
    onChange: (block: OverviewBlock) => void;
    /** an editor of the block opens or closes */
    onEditor: (open: boolean) => void;
}

/** Whether the editor of a block is open, told to the page */
const useEditor = (onEditor: (open: boolean) => void): [boolean, (open: boolean) => void] => {
    const [open, setOpen] = useState(false);
    return [open, (next) => { setOpen(next); onEditor(next); }];
};

/** Title, kind, the gear of a chart and (when editing) the move / remove buttons of a block */
const PanelFrame: React.FC<{
    title: string;
    kind: string;
    info?: React.ReactNode;
    actions: BlockActions;
    onSettings?: () => void;
    settingsTitle?: string;
    children: React.ReactNode;
}> = ({ title, kind, info, actions: { editing, onMove, onRemove, onShift, onSplit }, onSettings, settingsTitle = 'Edit the Vega-Lite spec', children }) => (
    <Card.Root {...cardProps}>
        <Card.Header py={2}>
            <HStack justify="space-between">
                <HStack gap={2}>
                    <Text fontSize="sm" fontWeight="semibold">{title}</Text>
                    <Badge size="xs" variant="subtle">{kind}</Badge>
                    <HStack gap={2} fontSize="xs" color="var(--color-text-muted)">{info}</HStack>
                </HStack>
                <HStack gap={0}>
                    {onSettings && (
                        <Button size="2xs" variant="ghost" onClick={onSettings} title={settingsTitle} aria-label={settingsTitle}>
                            <LuSettings />
                        </Button>
                    )}
                    {editing && (
                        <>
                            {onShift && (
                                <>
                                    <Button size="2xs" variant="ghost" onClick={() => onShift(-1)} title="To the column on the left"><LuArrowLeft /></Button>
                                    <Button size="2xs" variant="ghost" onClick={() => onShift(1)} title="To the column on the right"><LuArrowRight /></Button>
                                </>
                            )}
                            {onSplit && (
                                <Button size="2xs" variant="ghost" onClick={onSplit} title="Split into two columns"><LuColumns2 /></Button>
                            )}
                            <Button size="2xs" variant="ghost" onClick={() => onMove(-1)} title="Move up"><LuArrowUp /></Button>
                            <Button size="2xs" variant="ghost" onClick={() => onMove(1)} title="Move down"><LuArrowDown /></Button>
                            <Button size="2xs" variant="ghost" onClick={onRemove} title="Remove from the layout"><LuX /></Button>
                        </>
                    )}
                </HStack>
            </HStack>
        </Card.Header>
        <Card.Body pt={0}>{children}</Card.Body>
    </Card.Root>
);

type PanelProps<K extends OverviewBlock['kind']> = {
    jrJobId: string;
    files: JobData['files'];
    panel: Extract<OverviewBlock, { kind: K }>;
    actions: BlockActions;
};

/** The event types shown at first: a type with more rows (the timings of each batch) is a click away */
const EVENTS_SHOWN = 500;

/** The keys of a row around the values of its event */
const ROW_KEYS = new Set(['time', 'type', '_file', '_name']);

const eventText = (row: Record<string, unknown>) =>
    Object.entries(row)
        .filter(([key]) => !ROW_KEYS.has(key))
        .map(([key, value]) => `${key}=${typeof value === 'number' && !Number.isInteger(value) ? +(Math.abs(value) < 1e5 ? value.toPrecision(6) : value.toFixed(3)) : typeof value === 'object' ? JSON.stringify(value) : String(value)}`)
        .join('  ');

/** The log view: the rows of role `log` (the `logging` records of the job), and its events when asked */
export const LogPanel: React.FC<PanelProps<'logs'>> = ({ jrJobId, files, panel, actions }) => {
    const queryFiles = useQueryFiles(files, panel.files);
    const query = { roles: ['log' as const], files: queryFiles, limit: LOG_LIMIT };
    const { data: rows, isFetching, error: logError } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-job-data-rows', jrJobId, query],
        queryFn: () => getJobDataRows(jrJobId, query),
        staleTime: 30_000,
        placeholderData: (previous) => previous,
    });
    const present = useMemo(
        () => [...new Set((rows || []).map((r) => String(r.level ?? '')).filter(Boolean))],
        [rows],
    );
    const [levels, setLevels] = useState<string[] | null>(panel.levels ?? null);
    const [search, setSearch] = useState('');
    const [open, setOpen] = useState<number | null>(null);

    // the events: their types, and the rows of those picked
    const [withEvents, setWithEvents] = useState(false);
    const types = useMemo(() => {
        const counts = new Map<string, number>();
        panelFiles(files, panel.files).forEach((f) => f.events?.forEach((e) => {
            if (e.role !== 'log' && e.event) counts.set(e.event, (counts.get(e.event) || 0) + e.count);
        }));
        return [...counts.entries()];
    }, [files, panel.files]);
    const [pickedTypes, setPickedTypes] = useState<string[] | null>(null);
    const activeTypes = pickedTypes ?? types.filter(([, count]) => count <= EVENTS_SHOWN).map(([type]) => type);
    const eventQuery = { events: activeTypes, files: queryFiles, limit: LOG_LIMIT };
    const eventsOn = withEvents && activeTypes.length > 0;
    const { data: eventRows, isFetching: eventsFetching, error: eventError } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-job-data-rows', jrJobId, eventQuery],
        queryFn: () => getJobDataRows(jrJobId, eventQuery),
        enabled: eventsOn,
        staleTime: 30_000,
        placeholderData: (previous) => previous,
    });
    const error = logError ?? eventError;

    const all = useMemo(() => {
        const logs = (rows || [])
            .filter((r) => levels === null || levels.includes(String(r.level ?? '')))
            .map((row) => ({ row, event: false, text: `${row.logger ?? ''} ${row.message ?? ''}` }));
        const events = (eventsOn ? eventRows || [] : []).map((row) => ({ row, event: true, text: `${row.type ?? ''} ${eventText(row)}` }));
        return [...logs, ...events].sort((a, b) => (Number(a.row.time) || 0) - (Number(b.row.time) || 0));
    }, [rows, levels, eventsOn, eventRows]);
    const shown = useMemo(() => {
        const needle = search.trim().toLowerCase();
        return needle ? all.filter((item) => item.text.toLowerCase().includes(needle)) : all;
    }, [all, search]);
    const total = (rows?.length || 0) + (eventsOn ? eventRows?.length || 0 : 0);
    const truncated = (rows?.length || 0) >= LOG_LIMIT || (eventsOn && (eventRows?.length || 0) >= LOG_LIMIT);

    return (
        <PanelFrame
            title={panel.title || 'Logs'}
            kind="logs"
            actions={actions}
            info={<>
                {(isFetching || eventsFetching) && <Spinner size="xs" />}
                {rows && <Text>{shown.length} / {total}{truncated ? '+' : ''} records</Text>}
            </>}
        >
            <Wrap gap={1} mb={2} align="center">
                {present.map((level) => {
                    const on = levels === null || levels.includes(level);
                    return (
                        <Button
                            key={level}
                            size="2xs"
                            variant={on ? 'solid' : 'outline'}
                            onClick={() => {
                                const current = levels ?? present;
                                setLevels(on ? current.filter((l) => l !== level) : [...current, level]);
                            }}
                        >
                            {level}
                        </Button>
                    );
                })}
                {levels !== null && <Button size="2xs" variant="ghost" onClick={() => setLevels(null)}>all levels</Button>}
                {types.length > 0 && (
                    <Button
                        size="2xs"
                        variant={withEvents ? 'solid' : 'outline'}
                        aria-pressed={withEvents}
                        onClick={() => setWithEvents(!withEvents)}
                        title="Show the events of the job among the messages"
                    >
                        events
                    </Button>
                )}
                <Input size="xs" w="220px" placeholder={withEvents ? 'search messages / events' : 'search logger / message'} value={search} onChange={(e) => setSearch(e.target.value)} />
            </Wrap>
            {withEvents && (
                <Wrap gap={1} mb={2} align="center">
                    {types.map(([type, count]) => {
                        const on = activeTypes.includes(type);
                        return (
                            <Button
                                key={type}
                                size="2xs"
                                variant={on ? 'subtle' : 'outline'}
                                onClick={() => setPickedTypes(on ? activeTypes.filter((t) => t !== type) : [...activeTypes, type])}
                            >
                                {type} <Badge size="xs" variant="subtle">{count}</Badge>
                            </Button>
                        );
                    })}
                </Wrap>
            )}
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            {rows && !rows.length && !eventsOn && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No log records. A job writes them with <Code>bujang.instrumentation.setup_jsonl()</Code>.
                </Text>
            )}
            <Box maxH="360px" overflowY="auto" fontFamily="mono" fontSize="xs">
                {shown.map(({ row: r, event }, i) => (
                    <Box
                        key={i}
                        py="1px"
                        borderBottom="1px solid"
                        borderColor="var(--color-border)"
                        cursor={r.exception ? 'pointer' : undefined}
                        onClick={() => r.exception && setOpen(open === i ? null : i)}
                    >
                        <HStack gap={2} align="start">
                            <Text color="var(--color-text-muted)" flexShrink={0}>{clock(r.time)}</Text>
                            <Text
                                color={event ? 'var(--color-primary)' : levelColor(String(r.level ?? ''))}
                                w="60px"
                                flexShrink={0}
                                truncate
                                title={event ? String(r.type ?? '') : undefined}
                            >
                                {String((event ? r.type : r.level) ?? '')}
                            </Text>
                            {!event && <Text color="var(--color-text-muted)" flexShrink={0}>{String(r.logger ?? '')}</Text>}
                            <Text whiteSpace="pre-wrap" wordBreak="break-word">
                                {event ? eventText(r) : String(r.message ?? '')}{r.exception ? ' ▸' : ''}
                            </Text>
                        </HStack>
                        {open === i && !!r.exception && (
                            <Box as="pre" whiteSpace="pre-wrap" color="var(--color-status-failed)" pl={4}>{String(r.exception)}</Box>
                        )}
                    </Box>
                ))}
            </Box>
        </PanelFrame>
    );
};

/** Media shown before "show more" */
const MEDIA_PAGE = 24;
const isMedia = (type: string) => /^(image|audio|video)\//.test(type);

/** The images, sounds and videos of the artifact folders (output/, results/, ...) */
export const ArtifactPanel: React.FC<PanelProps<'artifacts'>> = ({ jrJobId, panel, actions }) => {
    const { data, isFetching, error } = useQuery<JobArtifacts, ApiError>({
        queryKey: ['bujang-job-artifacts', jrJobId],
        queryFn: () => getJobArtifacts(jrJobId),
        staleTime: 30_000,
        retry: false,
    });
    const [shown, setShown] = useState(MEDIA_PAGE);
    const [patterns, setPatterns] = useState(panel.files ?? '');
    const media = useMemo(
        () => panelFiles((data?.files || []).filter((f) => isMedia(f.media_type)), panel.files),
        [data, panel.files],
    );
    const setFiles = () => {
        const { files: _files, ...rest } = panel;
        const value = patterns.trim();
        if (value !== (panel.files ?? '')) actions.onChange(value ? { ...rest, files: value } : rest);
    };
    return (
        <PanelFrame
            title={panel.title || 'Artifacts'}
            kind="artifacts"
            actions={actions}
            info={<>
                {isFetching && <Spinner size="xs" />}
                {data && <Text>{media.length} file{media.length === 1 ? '' : 's'}{data.truncated ? ' (first files only)' : ''}</Text>}
            </>}
        >
            {actions.editing && (
                <Input
                    size="xs"
                    maxW="320px"
                    mb={2}
                    placeholder="files: paths or globs (output/*.png), all when empty"
                    value={patterns}
                    onChange={(e) => setPatterns(e.target.value)}
                    onBlur={setFiles}
                    onKeyDown={(e) => { if (e.key === 'Enter') setFiles(); }}
                />
            )}
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            {data && !media.length && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No image, sound or video in {panel.files ? <Code>{panel.files}</Code> : data.folders.map((f) => `${f}/`).join(', ')} of this job.
                </Text>
            )}
            <Flex gap={3} wrap="wrap" align="start">
                {media.slice(0, shown).map((f) => {
                    const url = jobArtifactUrl(jrJobId, f.path);
                    const type = f.media_type.split('/')[0];
                    return (
                        <Box key={f.path} flex="1 1 220px" maxW={media.length === 1 ? '100%' : '480px'} minW={0}>
                            {type === 'image' && (
                                <a href={url} target="_blank" rel="noopener noreferrer">
                                    <img src={url} alt={f.path} loading="lazy" style={{ maxWidth: '100%', maxHeight: 360 }} />
                                </a>
                            )}
                            {type === 'audio' && <audio src={url} controls preload="metadata" style={{ width: '100%' }} />}
                            {type === 'video' && <video src={url} controls preload="metadata" style={{ maxWidth: '100%', maxHeight: 360 }} />}
                            <Text fontSize="xs" fontFamily="mono" color="var(--color-text-muted)" wordBreak="break-all">{f.path}</Text>
                        </Box>
                    );
                })}
            </Flex>
            {media.length > shown && (
                <Button size="xs" variant="outline" mt={3} onClick={() => setShown(shown + MEDIA_PAGE)}>
                    Show more ({media.length - shown})
                </Button>
            )}
        </PanelFrame>
    );
};

type ArtifactFile = JobArtifacts['files'][number];

interface TreeFolder {
    folders: Map<string, TreeFolder>;
    files: { name: string; file: ArtifactFile }[];
}

const treeOf = (files: ArtifactFile[]): TreeFolder => {
    const root: TreeFolder = { folders: new Map(), files: [] };
    files.forEach((file) => {
        const parts = file.path.split('/');
        const name = parts.pop() as string;
        let folder = root;
        parts.forEach((part) => {
            let next = folder.folders.get(part);
            if (!next) folder.folders.set(part, (next = { folders: new Map(), files: [] }));
            folder = next;
        });
        folder.files.push({ name, file });
    });
    return root;
};

const filesIn = (folder: TreeFolder): ArtifactFile[] =>
    [...folder.files.map((f) => f.file), ...[...folder.folders.values()].flatMap(filesIn)];

/** A folder of the tree, and what is in it (the top ones are open) */
const FolderRows: React.FC<{ jrJobId: string; name: string; folder: TreeFolder; depth: number }> = ({ jrJobId, name, folder, depth }) => {
    const [open, setOpen] = useState(depth === 0);
    const inside = useMemo(() => filesIn(folder), [folder]);
    const indent = `${depth * 20}px`;
    return (
        <>
            <HStack
                as="button"
                gap={2}
                w="100%"
                pl={indent}
                py="2px"
                cursor="pointer"
                aria-expanded={open}
                _hover={{ bg: 'var(--color-bg-hover)' }}
                onClick={() => setOpen(!open)}
            >
                {open ? <LuChevronDown /> : <LuChevronRight />}
                <LuFolder />
                <Text>{name}/</Text>
                <Text color="var(--color-text-muted)">
                    {inside.length} file{inside.length === 1 ? '' : 's'} · {formatSize(inside.reduce((sum, f) => sum + f.size, 0))}
                </Text>
            </HStack>
            {open && (
                <>
                    {[...folder.folders.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([child, value]) => (
                        <FolderRows key={child} jrJobId={jrJobId} name={child} folder={value} depth={depth + 1} />
                    ))}
                    {[...folder.files].sort((a, b) => a.name.localeCompare(b.name)).map(({ name: fileName, file }) => {
                        const url = jobArtifactUrl(jrJobId, file.path);
                        return (
                            <HStack key={file.path} gap={2} pl={`${(depth + 1) * 20 + 4}px`} py="2px" _hover={{ bg: 'var(--color-bg-hover)' }}>
                                <LuFile />
                                <a href={url} download={fileName} title={`Download ${file.path}`} style={{ color: 'var(--color-primary)', wordBreak: 'break-all' }}>
                                    {fileName}
                                </a>
                                <Text color="var(--color-text-muted)" flexShrink={0}>{formatSize(file.size)}</Text>
                                <HStack gap={3} ml="auto" pr={2} flexShrink={0} color="var(--color-text-muted)">
                                    <Text>{new Date(file.mtime * 1000).toLocaleString()}</Text>
                                    <a href={url} target="_blank" rel="noopener noreferrer" title="Open in a new tab"><LuExternalLink /></a>
                                    <a href={url} download={fileName} title="Download"><LuDownload /></a>
                                </HStack>
                            </HStack>
                        );
                    })}
                </>
            )}
        </>
    );
};

/** The tree of the artifact folders (output/, results/, ...), its files to download */
export const FilesPanel: React.FC<PanelProps<'files'>> = ({ jrJobId, panel, actions }) => {
    const { data, isFetching, error } = useQuery<JobArtifacts, ApiError>({
        queryKey: ['bujang-job-artifacts', jrJobId],
        queryFn: () => getJobArtifacts(jrJobId),
        staleTime: 30_000,
        retry: false,
    });
    const tree = useMemo(() => treeOf(data?.files || []), [data]);
    return (
        <PanelFrame
            title={panel.title || 'Files'}
            kind="files"
            actions={actions}
            info={<>
                {isFetching && <Spinner size="xs" />}
                {data && <Text>{data.files.length} file{data.files.length === 1 ? '' : 's'}{data.truncated ? ' (first files only)' : ''}</Text>}
            </>}
        >
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            {data && !data.files.length && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No file in {data.folders.map((f) => `${f}/`).join(', ')} of this job.
                </Text>
            )}
            <Box maxH="420px" overflowY="auto" fontFamily="mono" fontSize="xs">
                {[...tree.folders.entries()].map(([name, folder]) => (
                    <FolderRows key={name} jrJobId={jrJobId} name={name} folder={folder} depth={0} />
                ))}
            </Box>
        </PanelFrame>
    );
};

/** The value of a dotted field of a row */
const valueOf = (row: Record<string, unknown>, field: string): unknown =>
    field in row
        ? row[field]
        : field.split('.').reduce<unknown>((v, key) => (v && typeof v === 'object' ? (v as Record<string, unknown>)[key] : undefined), row);

type Stats = Record<StatName, number>;

/** Every statistic, and those shown by default */
const ALL_STATS: StatName[] = ['total', 'busy', 'count', 'mean', 'std', 'min', 'median', 'p95', 'p99', 'max'];
const STATS: StatName[] = ['count', 'mean', 'std', 'min', 'median', 'p95', 'p99', 'max'];

const STAT_HELP: Partial<Record<StatName, string>> = {
    total: 'sum of the values',
    busy: 'total over the time from the first start to the last end of these rows',
};

const splitBy = (by: string | undefined) => (by ?? '').split(',').map((f) => f.trim()).filter(Boolean);

const isNumber = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** The statistics of some numbers (std of a sample, percentiles interpolated), `busy` over the window of their rows; null without any */
const statsOf = (values: number[], window: number): Stats | null => {
    const n = values.length;
    if (!n) return null;
    const sorted = [...values].sort((a, b) => a - b);
    const quantile = (q: number) => {
        const at = (n - 1) * q;
        const low = Math.floor(at);
        const high = Math.min(low + 1, n - 1);
        return sorted[low] + (sorted[high] - sorted[low]) * (at - low);
    };
    const total = values.reduce((sum, v) => sum + v, 0);
    const mean = total / n;
    const std = n > 1 ? Math.sqrt(values.reduce((sum, v) => sum + (v - mean) ** 2, 0) / (n - 1)) : NaN;
    return { total, busy: n > 1 && window > 0 ? total / window : NaN, count: n, mean, std, min: sorted[0], median: quantile(0.5), p95: quantile(0.95), p99: quantile(0.99), max: sorted[n - 1] };
};

const formatShare = (value: number) => (Number.isFinite(value) ? `${(100 * value).toFixed(1)}%` : '—');

const formatStat = (value: number) => {
    if (!Number.isFinite(value)) return '—';
    if (Number.isInteger(value)) return value.toLocaleString();
    const size = Math.abs(value);
    if (size >= 1000) return value.toLocaleString(undefined, { maximumFractionDigits: 1 });
    return size !== 0 && size < 1e-3 ? value.toExponential(3) : String(+value.toPrecision(5));
};

/** The table rows of a metric: one, or one per value of its `by` fields, the largest total first */
const metricRows = (m: StatsMetric, rows: Record<string, unknown>[]): { label: string | null; stats: Stats | null }[] => {
    const by = splitBy(m.by);
    const groups = new Map<string, Record<string, unknown>[]>();
    rows.forEach((r) => {
        if (!isNumber(valueOf(r, m.field))) return;
        const label = by.map((f) => valueOf(r, f)).filter((v) => v !== undefined && v !== null).join(' ');
        const group = groups.get(label);
        if (group) group.push(r); else groups.set(label, [r]);
    });
    if (!by.length && !groups.size) return [{ label: null, stats: null }];
    return [...groups.entries()]
        .map(([label, group]) => {
            let first = Infinity;
            let last = -Infinity;
            group.forEach((r) => {
                const start = valueOf(r, 'start');
                const end = valueOf(r, 'end');
                if (isNumber(start)) first = Math.min(first, start);
                if (isNumber(end)) last = Math.max(last, end);
            });
            const stats = statsOf(group.map((r) => valueOf(r, m.field) as number), last - first);
            return { label: by.length ? label || '(none)' : null, stats };
        })
        .sort((a, b) => (b.stats?.total ?? 0) - (a.stats?.total ?? 0));
};

/** A table of the statistics of number fields, picked with its gear */
export const StatsPanel: React.FC<PanelProps<'stats'>> = ({ jrJobId, files, panel, actions }) => {
    const metrics = useMemo(() => panel.metrics ?? [], [panel.metrics]);
    const show = panel.show?.length ? panel.show : STATS;
    const queryFiles = useQueryFiles(files);
    const [open, setOpen] = useEditor(actions.onEditor);
    // a query per event, of the fields it needs
    const events = useMemo(() => [...new Set(metrics.map((m) => m.event))], [metrics]);
    const results = useQueries({
        queries: events.map((event) => {
            const query = {
                files: queryFiles,
                events: event ? [event] : undefined,
                fields: [...new Set([
                    ...metrics.filter((m) => m.event === event).flatMap((m) => [m.field, ...splitBy(m.by)]),
                    ...(show.includes('busy') ? ['start', 'end'] : []),
                ])],
                limit: ROW_LIMIT,
            };
            return {
                queryKey: ['bujang-job-data-rows', jrJobId, query],
                queryFn: () => getJobDataRows(jrJobId, query),
                staleTime: 30_000,
            };
        }),
    });
    const error = results.find((r) => r.error)?.error as ApiError | undefined;
    const rowsOf = (event: string) => results[events.indexOf(event)]?.data;
    const truncated = results.some((r) => (r.data?.length ?? 0) >= ROW_LIMIT);

    return (
        <PanelFrame
            title={panel.title || 'Stats'}
            kind="stats"
            actions={actions}
            onSettings={() => setOpen(true)}
            settingsTitle="Pick the fields of the stats"
            info={<>
                {results.some((r) => r.isFetching) && <Spinner size="xs" />}
                {truncated && <Text>first {ROW_LIMIT} rows only</Text>}
            </>}
        >
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            {!metrics.length && (
                <HStack gap={3}>
                    <Text fontSize="sm" color="var(--color-text-muted)">No field picked.</Text>
                    <Button size="xs" variant="outline" onClick={() => setOpen(true)}><LuSettings /> Configure</Button>
                </HStack>
            )}
            {metrics.length > 0 && (
                <Box overflowX="auto">
                    <Table.Root size="sm" variant="line">
                        <Table.Header>
                            <Table.Row>
                                <Table.ColumnHeader>field</Table.ColumnHeader>
                                {show.map((name) => <Table.ColumnHeader key={name} textAlign="end" title={STAT_HELP[name]}>{name}</Table.ColumnHeader>)}
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {metrics.map((m, i) => {
                                const rows = rowsOf(m.event);
                                const lines = rows ? metricRows(m, rows) : [{ label: null, stats: null }];
                                return lines.map(({ label, stats }) => (
                                    <Table.Row key={`${i}:${m.event}:${m.field}:${label ?? ''}`}>
                                        <Table.Cell fontFamily="mono" fontSize="xs" whiteSpace="nowrap" title={`${m.field} of the ${m.event || 'records'} rows`}>
                                            {label !== null
                                                ? <>{m.title ? `${m.title} ` : ''}{label}</>
                                                : m.title || <>{m.field} <Text as="span" color="var(--color-text-muted)">{m.event}</Text></>}
                                        </Table.Cell>
                                        {show.map((name) => (
                                            <Table.Cell key={name} fontFamily="mono" fontSize="xs" textAlign="end">
                                                {stats ? (name === 'busy' ? formatShare(stats.busy) : formatStat(stats[name])) : rows ? '—' : ''}
                                            </Table.Cell>
                                        ))}
                                    </Table.Row>
                                ));
                            })}
                        </Table.Body>
                    </Table.Root>
                </Box>
            )}
            {open && (
                <StatsEditor
                    files={files}
                    panel={panel}
                    onClose={() => setOpen(false)}
                    onApply={(next) => { setOpen(false); actions.onChange(next); }}
                />
            )}
        </PanelFrame>
    );
};

/** The fields of a stats block (its gear): the number fields of every event, and a title for the picked ones */
const StatsEditor: React.FC<{
    files: JobData['files'];
    panel: Extract<OverviewBlock, { kind: 'stats' }>;
    onClose: () => void;
    onApply: (panel: OverviewBlock) => void;
}> = ({ files, panel, onClose, onApply }) => {
    const [title, setTitle] = useState(panel.title ?? '');
    const [metrics, setMetrics] = useState<StatsMetric[]>(panel.metrics ?? []);
    const [show, setShow] = useState<StatName[]>(panel.show?.length ? panel.show : STATS);
    const fields = useMemo(() => {
        const events = [...new Set(files.flatMap((f) => f.events?.map((e) => e.event) || []))];
        return events
            .map((event) => ({ event, names: mergeFields(files, event).filter((f) => f.type === 'number').map((f) => f.name) }))
            .filter((e) => e.names.length);
    }, [files]);
    const same = (m: StatsMetric, event: string, field: string) => m.event === event && m.field === field;
    const toggle = (event: string, field: string) => setMetrics(
        metrics.some((m) => same(m, event, field))
            ? metrics.filter((m) => !same(m, event, field))
            : [...metrics, { event, field }],
    );
    const edit = (i: number, key: 'title' | 'by', value: string) => setMetrics(metrics.map((m, k) => {
        if (k !== i) return m;
        const next = { ...m, [key]: value };
        if (!value) delete next[key];
        return next;
    }));

    return (
        <Dialog.Root open onOpenChange={(d) => { if (!d.open) onClose(); }} size="xl" closeOnInteractOutside={false}>
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content className="bujang-dialog" maxH="88vh" display="flex" flexDirection="column">
                    <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                        <Dialog.Title fontSize="md" color="var(--color-text)">Stats</Dialog.Title>
                    </Dialog.Header>
                    <Dialog.Body p={4} flex={1} minH={0} overflowY="auto">
                        <VStack align="stretch" gap={4}>
                            <VStack align="stretch" gap={0}>
                                <Text fontSize="xs" color="var(--color-text-muted)">title</Text>
                                <Input size="sm" w="260px" value={title} onChange={(e) => setTitle(e.target.value)} />
                            </VStack>
                            {fields.map(({ event, names }) => (
                                <Box key={event || '(records)'}>
                                    <Text fontSize="xs" color="var(--color-text-muted)" mb={1}>{event || '(records)'}</Text>
                                    <Wrap gap={1}>
                                        {names.map((name) => (
                                            <Button
                                                key={name}
                                                size="2xs"
                                                variant={metrics.some((m) => same(m, event, name)) ? 'solid' : 'outline'}
                                                onClick={() => toggle(event, name)}
                                            >
                                                {name}
                                            </Button>
                                        ))}
                                    </Wrap>
                                </Box>
                            ))}
                            <Box>
                                <Text fontSize="xs" color="var(--color-text-muted)" mb={1}>statistics</Text>
                                <Wrap gap={1}>
                                    {ALL_STATS.map((name) => (
                                        <Button
                                            key={name}
                                            size="2xs"
                                            title={STAT_HELP[name]}
                                            variant={show.includes(name) ? 'solid' : 'outline'}
                                            onClick={() => setShow(ALL_STATS.filter((s) => (s === name ? !show.includes(s) : show.includes(s))))}
                                        >
                                            {name}
                                        </Button>
                                    ))}
                                </Wrap>
                            </Box>
                            {metrics.length > 0 && (
                                <Box>
                                    <Text fontSize="xs" color="var(--color-text-muted)" mb={1}>rows of the table, their names, and the fields to split them by</Text>
                                    <VStack align="stretch" gap={1}>
                                        {metrics.map((m, i) => (
                                            <HStack key={`${m.event}:${m.field}`} gap={2}>
                                                <Text fontSize="xs" fontFamily="mono" w="260px" truncate title={`${m.event} ${m.field}`}>
                                                    {m.field} <Text as="span" color="var(--color-text-muted)">{m.event}</Text>
                                                </Text>
                                                <Input size="xs" w="220px" placeholder={m.field} value={m.title ?? ''} onChange={(e) => edit(i, 'title', e.target.value)} />
                                                <Input size="xs" w="180px" placeholder="by: name,worker" title="Comma separated fields: a row per value of them" value={m.by ?? ''} onChange={(e) => edit(i, 'by', e.target.value)} />
                                                <Button size="2xs" variant="ghost" title="Move up" onClick={() => setMetrics(swapped(metrics, i, -1) ?? metrics)}><LuArrowUp /></Button>
                                                <Button size="2xs" variant="ghost" title="Move down" onClick={() => setMetrics(swapped(metrics, i, 1) ?? metrics)}><LuArrowDown /></Button>
                                                <Button size="2xs" variant="ghost" title="Remove" onClick={() => setMetrics(without(metrics, i))}><LuX /></Button>
                                            </HStack>
                                        ))}
                                    </VStack>
                                </Box>
                            )}
                        </VStack>
                    </Dialog.Body>
                    <Dialog.Footer py={3} px={4} borderTop="1px solid" borderColor="var(--color-border)">
                        <Text fontSize="xs" color="var(--color-text-muted)" mr="auto">Applied to the layout of this page: save the layout to keep it.</Text>
                        <Button size="sm" variant="outline" onClick={onClose}>Cancel</Button>
                        <Button
                            size="sm"
                            onClick={() => onApply({
                                kind: 'stats',
                                ...(title.trim() ? { title: title.trim() } : {}),
                                metrics,
                                ...(show.length && show.join() !== STATS.join() ? { show } : {}),
                            })}
                            bg="var(--color-primary)"
                            color="var(--color-primary-text)"
                            _hover={{ bg: 'var(--color-primary-hover)' }}
                        >
                            Apply
                        </Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};

/** The spec of a chart (the panel's, else of its builder fields, else of guessed ones) and its rows */
const useChart = (jrJobId: string, files: JobData['files'], panel: ChartBlock) => {
    const event = panel.event ?? '';
    const used = useMemo(() => panelFiles(files, panel.files), [files, panel.files]);
    const fields = useMemo(() => mergeFields(used, event), [used, event]);
    const fieldMap = useMemo(() => new Map([...fields, ...FILE_FIELDS].map((f) => [f.name, f])), [fields]);
    const builder = useMemo(
        () => (panel.spec ? null : builderOfPanel(panel) ?? guessBuilder(fields, filesWithEvent(used, event).length > 1)),
        [panel, fields, used, event],
    );
    const spec = useMemo(() => {
        if (panel.spec) return { data: { name: 'rows' }, ...panel.spec };
        return builder ? buildSpec(builder, fieldMap) : null;
    }, [panel.spec, builder, fieldMap]);

    const queryFiles = useQueryFiles(files, panel.files);
    const query = useMemo(() => {
        // a built chart: only its fields, only the rows having its x and y; a spec: whole rows
        const wanted = builder && spec ? [...specFields(spec)].filter((f) => !f.startsWith('_') && fieldMap.has(f)) : [];
        const required = builder
            ? [builder.x, builder.yAggregate === 'count' ? '' : builder.y].filter((f) => f && !f.startsWith('_') && fieldMap.has(f))
            : [];
        return {
            files: queryFiles,
            events: event ? panelEvents(event) : undefined,
            fields: wanted.length ? wanted : undefined,
            require: required.length ? required : undefined,
            limit: ROW_LIMIT,
        };
    }, [builder, spec, fieldMap, queryFiles, event]);
    const ready = !!spec && fields.length > 0;
    const { data: rows, isFetching, error } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-job-data-rows', jrJobId, query],
        queryFn: () => getJobDataRows(jrJobId, query),
        enabled: ready,
        staleTime: 30_000,
        placeholderData: (previous) => previous,
    });
    return { event, spec, fields, ready, rows, isFetching, error };
};

/** The chart of a block, or why there is none */
const ChartView: React.FC<{
    chart: ReturnType<typeof useChart>;
    /** the rows drawn, those of the chart when absent */
    rows?: Record<string, unknown>[];
    files?: string;
    controls?: HTMLElement | null;
}> = ({ chart, rows = chart.rows, files, controls }) => (
    <>
        {!chart.fields.length && (
            <Text fontSize="sm" color="var(--color-text-muted)">
                No <Code>{chart.event || 'records'}</Code> rows in {files ? <Code>{files}</Code> : 'the data files'} of this job.
            </Text>
        )}
        {chart.error && (
            <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{chart.error.message}</Alert.Description></Alert.Root>
        )}
        {chart.ready && chart.spec && rows && <VegaChart spec={chart.spec} rows={rows} controls={controls} />}
    </>
);

/** A chart of one or several events */
export const ChartPanel: React.FC<PanelProps<'chart'>> = ({ jrJobId, files, panel, actions }) => {
    const chart = useChart(jrJobId, files, panel);
    const [open, setOpen] = useEditor(actions.onEditor);
    // the inputs of the chart, on the line of its title
    const [controls, setControls] = useState<HTMLElement | null>(null);
    const { event, rows, isFetching } = chart;
    const [skip, setSkip] = useState(panel.skip ?? 0);
    const shown = useMemo(() => rows && skipFirst(rows, chart.spec, skip), [rows, chart.spec, skip]);
    // kept in the layout when it is edited
    const saveSkip = () => {
        if (!actions.editing || skip === (panel.skip ?? 0)) return;
        const { skip: _skip, ...rest } = panel;
        actions.onChange(skip ? { ...rest, skip } : rest);
    };
    return (
        <PanelFrame
            title={panel.title || event || 'records'}
            kind={event ? `chart · ${event}` : 'chart'}
            actions={actions}
            onSettings={() => setOpen(true)}
            info={<>
                {isFetching && <Spinner size="xs" />}
                {rows && <Text>{rows.length}{rows.length >= ROW_LIMIT ? '+' : ''} rows</Text>}
                <SkipInput value={skip} onChange={setSkip} onDone={saveSkip} />
                <Box
                    ref={setControls}
                    css={{
                        '& > div': { display: 'flex', flexWrap: 'wrap', gap: '8px' },
                        '& label': { display: 'flex', alignItems: 'center', gap: '4px' },
                        '& select, & input': {
                            color: 'var(--color-text)',
                            background: 'var(--color-bg-card)',
                            border: '1px solid var(--color-border)',
                            borderRadius: '4px',
                            padding: '1px 4px',
                        },
                    }}
                />
            </>}
        >
            <ChartView chart={chart} rows={shown} files={panel.files} controls={controls} />
            {open && (
                <ChartEditor
                    jrJobId={jrJobId}
                    files={files}
                    panel={panel}
                    spec={chart.spec}
                    onClose={() => setOpen(false)}
                    onApply={(next) => { setOpen(false); actions.onChange(next); }}
                />
            )}
        </PanelFrame>
    );
};

const specText = (spec: Record<string, unknown> | null) => JSON.stringify(spec ?? {}, null, 2);

/** The Vega-Lite editor of a chart (its gear): the title, the events, the files and the spec, with a preview */
const ChartEditor: React.FC<{
    jrJobId: string;
    files: JobData['files'];
    panel: ChartBlock;
    /** the spec drawn now */
    spec: Record<string, unknown> | null;
    onClose: () => void;
    onApply: (panel: ChartBlock) => void;
}> = ({ jrJobId, files, panel, spec, onClose, onApply }) => {
    const [title, setTitle] = useState(panel.title ?? '');
    const [event, setEvent] = useState(panel.event ?? '');
    const [paths, setPaths] = useState(panel.files ?? '');
    const initialText = useMemo(() => specText(spec), []); // eslint-disable-line react-hooks/exhaustive-deps
    const [text, setText] = useState(initialText);

    const { parsed, problem } = useMemo(() => {
        try {
            const value: unknown = JSON.parse(text);
            if (!value || typeof value !== 'object' || Array.isArray(value)) return { parsed: null, problem: 'expected a JSON object' };
            return { parsed: value as Record<string, unknown>, problem: null };
        } catch (err) {
            return { parsed: null, problem: err instanceof Error ? err.message : String(err) };
        }
    }, [text]);
    // the preview follows the typing with a delay, and keeps the last spec that parses
    const [preview, setPreview] = useState({ spec: parsed ?? {}, event, files: paths });
    useEffect(() => {
        if (!parsed) return undefined;
        const timer = window.setTimeout(() => setPreview({ spec: parsed, event, files: paths }), 400);
        return () => window.clearTimeout(timer);
    }, [parsed, event, paths]);
    const draft = useMemo<ChartBlock>(
        () => ({ kind: 'chart', event: preview.event, files: preview.files || undefined, spec: preview.spec }),
        [preview],
    );
    const chart = useChart(jrJobId, files, draft);

    const known = useMemo(
        () => [...new Set(files.flatMap((f) => f.events?.map((e) => e.event) || []))].filter(Boolean),
        [files],
    );
    const picked = panelEvents(event).filter(Boolean);
    const toggle = (name: string) =>
        setEvent((picked.includes(name) ? picked.filter((e) => e !== name) : [...picked, name]).join(','));

    const apply = () => {
        if (!parsed) return;
        const { title: _title, event: _event, files: _files, spec: _spec, ...fields } = panel;
        onApply({
            // a spec left as drawn: the builder fields of the panel stay
            ...(text === initialText && !panel.spec ? fields : { kind: 'chart' as const, spec: parsed }),
            ...(panel.skip ? { skip: panel.skip } : {}),
            ...(title.trim() ? { title: title.trim() } : {}),
            event,
            ...(paths.trim() ? { files: paths.trim() } : {}),
        });
    };

    return (
        <Dialog.Root
            open
            onOpenChange={(d) => { if (!d.open) onClose(); }}
            size="cover"
            // Escape closes Monaco's own widgets
            closeOnEscape={false}
            closeOnInteractOutside={false}
        >
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content className="bujang-dialog" maxW="1500px" h="min(860px, 92vh)" display="flex" flexDirection="column">
                    <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                        <Dialog.Title fontSize="md" color="var(--color-text)">Vega-Lite chart</Dialog.Title>
                    </Dialog.Header>
                    <Dialog.Body p={4} flex={1} minH={0} overflowY="auto">
                        <Wrap gap={3} mb={3} align="end">
                            <VStack align="stretch" gap={0}>
                                <Text fontSize="xs" color="var(--color-text-muted)">title</Text>
                                <Input size="sm" w="220px" value={title} onChange={(e) => setTitle(e.target.value)} />
                            </VStack>
                            <VStack align="stretch" gap={0}>
                                <Text fontSize="xs" color="var(--color-text-muted)">files (paths or globs, all when empty)</Text>
                                <Input size="sm" w="260px" placeholder="output/*.jsonl" value={paths} onChange={(e) => setPaths(e.target.value)} />
                            </VStack>
                            <VStack align="stretch" gap={0}>
                                <Text fontSize="xs" color="var(--color-text-muted)">events (the rows have theirs as "type")</Text>
                                <Wrap gap={1}>
                                    {[...new Set([...known, ...picked])].map((name) => (
                                        <Button key={name} size="xs" variant={picked.includes(name) ? 'solid' : 'outline'} onClick={() => toggle(name)}>
                                            {name}
                                        </Button>
                                    ))}
                                </Wrap>
                            </VStack>
                        </Wrap>
                        <Flex gap={4} direction={{ base: 'column', lg: 'row' }}>
                            <Box flex="1" minW={0}>
                                <Text fontSize="xs" color="var(--color-text-muted)" mb={1}>Vega-Lite spec (data: the dataset "rows")</Text>
                                <MonacoEditor value={text} onChange={setText} language="json" height="480px" />
                                {problem && <Text fontSize="xs" color="var(--color-status-failed)" mt={1}>{problem}</Text>}
                            </Box>
                            <Box flex="1" minW={0}>
                                <HStack gap={2} mb={1} fontSize="xs" color="var(--color-text-muted)">
                                    <Text>Preview</Text>
                                    {chart.isFetching && <Spinner size="xs" />}
                                    {chart.rows && <Text>{chart.rows.length} rows</Text>}
                                </HStack>
                                <ChartView chart={chart} files={preview.files} />
                                <Text fontSize="xs" color="var(--color-text-muted)" mt={2}>
                                    Fields: {chart.fields.map((f) => f.name).join(', ') || '—'}
                                </Text>
                            </Box>
                        </Flex>
                    </Dialog.Body>
                    <Dialog.Footer py={3} px={4} borderTop="1px solid" borderColor="var(--color-border)">
                        <Text fontSize="xs" color="var(--color-text-muted)" mr="auto">Applied to the layout of this page: save the layout to keep it.</Text>
                        <Button size="sm" variant="outline" onClick={onClose}>Cancel</Button>
                        <Button
                            size="sm"
                            onClick={apply}
                            disabled={!parsed}
                            bg="var(--color-primary)"
                            color="var(--color-primary-text)"
                            _hover={{ bg: 'var(--color-primary-hover)' }}
                        >
                            Apply
                        </Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};

const SOURCE_TEXT: Record<JobOverviewLayout['source']['kind'], string> = {
    experiment: 'saved for the experiment',
    script: 'saved for the script',
    file: 'from the file',
    plugin: 'from the plugin',
    setting: 'the default layout (settings)',
    default: 'the built-in layout',
};

/** The layout shown: the one of the job, or the built-in explorer of its data */
export type OverviewView = 'job' | 'explore';

type LayoutSource = JobOverviewLayout['source'];

export const layoutKeyOf = (source: LayoutSource) => `${source.kind}:${source.name ?? ''}`;

/** A layout in the list: the name of its file, or what it was saved for */
const layoutLabel = ({ kind, name }: LayoutSource) => {
    if (kind === 'default') return 'Built-in';
    if (kind === 'setting') return 'Default (settings)';
    if (kind === 'file') return (name ?? '').split('/').pop();
    return `${kind}: ${name}`;
};

/** The choice of the layout, where it comes from, and the buttons to edit, save and reset it */
export const LayoutBar: React.FC<{
    found: JobOverviewLayout;
    /** where the layout shown comes from */
    source: LayoutSource;
    view: OverviewView;
    /** `layout`: the key of the layout to show */
    onView: (view: OverviewView, layout?: string) => void;
    dirty: boolean;
    editing: boolean;
    saving: boolean;
    onEdit: (on: boolean) => void;
    onSave: (target: 'experiment' | 'script' | 'default') => void;
    onDiscard: () => void;
    onReset: () => void;
}> = ({ found, source, view, onView, dirty, editing, saving, onEdit, onSave, onDiscard, onReset }) => {
    const { keys } = found;
    const saved = source.kind === 'experiment' || source.kind === 'script';
    return (
        <Card.Root {...cardProps}>
            <Card.Body py={2}>
                <Wrap gap={2} align="center" justify="space-between">
                    <HStack gap={2} fontSize="sm">
                        <Text fontWeight="semibold">Layout</Text>
                        <NativeSelect.Root size="xs" w="220px">
                            <NativeSelect.Field
                                value={view === 'explore' ? 'explore' : layoutKeyOf(source)}
                                onChange={(e) => (e.target.value === 'explore' ? onView('explore') : onView('job', e.target.value))}
                                aria-label="Layout"
                            >
                                {found.layouts.map((entry, i) => (
                                    <option key={layoutKeyOf(entry.source)} value={layoutKeyOf(entry.source)}>
                                        {entry.label ?? layoutLabel(entry.source)}{i === 0 ? ' (this job)' : ''}
                                    </option>
                                ))}
                                <option value="explore">Explore data</option>
                            </NativeSelect.Field>
                            <NativeSelect.Indicator />
                        </NativeSelect.Root>
                        <Text color="var(--color-text-muted)">
                            {view === 'job'
                                ? <>{SOURCE_TEXT[source.kind]} {source.name && <Code>{source.name}</Code>}</>
                                : 'plot the data of the job, and add the charts to its layout'}
                        </Text>
                        {dirty && <Badge size="xs" colorPalette="orange">not saved</Badge>}
                    </HStack>
                    <Wrap gap={1}>
                        {view === 'job' && (
                            <Button size="xs" variant={editing ? 'solid' : 'outline'} onClick={() => onEdit(!editing)}>
                                {editing ? 'Done' : 'Edit'}
                            </Button>
                        )}
                        {dirty && (
                            <>
                                {keys.experiment && (
                                    <Button size="xs" variant="outline" loading={saving} onClick={() => onSave('experiment')}
                                        title="Every job of this experiment gets this layout">
                                        Save for experiment <Code ml={1}>{keys.experiment}</Code>
                                    </Button>
                                )}
                                <Button size="xs" variant="outline" loading={saving} onClick={() => onSave('script')}
                                    title="Every job of this script gets this layout (unless its experiment has one)">
                                    Save for script <Code ml={1}>{keys.script}</Code>
                                </Button>
                                <Button size="xs" variant="outline" loading={saving} onClick={() => onSave('default')}
                                    title="The overview_layout setting: the jobs without a saved or plugin layout">
                                    Save as default
                                </Button>
                                <Button size="xs" variant="ghost" onClick={onDiscard}>Discard</Button>
                            </>
                        )}
                        {view === 'job' && saved && !dirty && (
                            <Button size="xs" variant="ghost" loading={saving} onClick={onReset}
                                title={`Remove the layout saved for the ${source.kind} ${source.name}`}>
                                Reset
                            </Button>
                        )}
                    </Wrap>
                </Wrap>
            </Card.Body>
        </Card.Root>
    );
};

/** A new Vega-Lite block: the first plotted event of the job, its fields guessed */
const newChart = (files: JobData['files']): OverviewBlock => {
    const events = files.flatMap((f) => f.events || []);
    const event = (events.find((e) => e.role === 'metric') ?? events[0])?.event ?? '';
    const fields = mergeFields(files, event);
    const map = new Map([...fields, ...FILE_FIELDS].map((f) => [f.name, f]));
    const spec = buildSpec(guessBuilder(fields, filesWithEvent(files, event).length > 1), map);
    return { kind: 'chart', title: 'Vega-Lite', event, spec };
};

/** `list` with the items i and i + by exchanged; null when there is no i + by */
const swapped = <T, >(list: T[], i: number, by: number): T[] | null => {
    const j = i + by;
    if (j < 0 || j >= list.length) return null;
    const out = [...list];
    [out[i], out[j]] = [out[j], out[i]];
    return out;
};

const replaced = <T, >(list: T[], i: number, item: T): T[] => list.map((x, k) => (k === i ? item : x));
const without = <T, >(list: T[], i: number): T[] => list.filter((_, k) => k !== i);

const AddButtons: React.FC<{ files: JobData['files']; blocks: OverviewBlock[]; onAdd: (block: OverviewBlock) => void; children?: React.ReactNode }> = ({ files, blocks, onAdd, children }) => (
    <Wrap gap={1}>
        <Button size="2xs" variant="outline" onClick={() => onAdd(newChart(files))}><LuPlus /> Vega-Lite</Button>
        {blocks.map((block) => (
            <Button key={block.title} size="2xs" variant="outline" onClick={() => onAdd(block)}>
                <LuPlus /> {block.title}
            </Button>
        ))}
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'artifacts', title: 'Artifacts' })}><LuPlus /> Artifacts</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'files', title: 'Files' })}><LuPlus /> Files</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'stats', title: 'Stats' })}><LuPlus /> Stats</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'logs', title: 'Logs' })}><LuPlus /> Logs</Button>
        {children}
    </Wrap>
);

/** Most columns of a columns panel (MAX_COLUMNS of the server) */
const MAX_COLUMNS = 6;

/** The panels of a layout */
export const LayoutPanels: React.FC<{
    jrJobId: string;
    /** those of the picked rank with `oneRank` */
    files: JobData['files'];
    oneRank: boolean;
    layout: OverviewLayout;
    /** the charts of the built-in layout */
    available: OverviewBlock[];
    editing: boolean;
    onChange: (layout: OverviewLayout) => void;
    onEditor: (open: boolean) => void;
}> = ({ jrJobId, files, oneRank, layout, available, editing, onChange, onEditor }) => {
    const { panels } = layout;
    const setPanels = (next: OverviewPanel[] | null) => next && onChange({ panels: next });
    // without widths: the same for all
    const setColumns = (i: number, columns: OverviewBlock[][], widths?: number[]) => setPanels(replaced(panels, i, {
        kind: 'columns',
        columns,
        ...(widths && widths.some((w) => w !== widths[0]) ? { widths } : {}),
    }));

    const block = (panel: OverviewBlock, key: string, actions: BlockActions) => {
        // a block edited or moved starts again (its filters, its rows)
        const id = `${key}:${JSON.stringify(panel)}`;
        if (panel.kind === 'artifacts') {
            return <ArtifactPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
        }
        if (panel.kind === 'stats') {
            return <StatsPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
        }
        if (panel.kind === 'files') {
            return <FilesPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
        }
        return panel.kind === 'logs'
            ? <LogPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />
            : <ChartPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
    };

    const columnsPanel = ({ columns, widths: given }: ColumnsPanel, i: number) => {
        const widths = given ?? columns.map(() => 1);
        return (
        <Box
            key={`columns-${i}`}
            {...(editing ? { border: '1px dashed', borderColor: 'var(--color-border)', borderRadius: 'md', p: 2 } : {})}
        >
            {editing && (
                <HStack justify="space-between" mb={2}>
                    <HStack gap={2}>
                        <Text fontSize="xs" color="var(--color-text-muted)">{columns.length} column{columns.length > 1 ? 's' : ''}</Text>
                        <Button size="2xs" variant="outline" disabled={columns.length >= MAX_COLUMNS} onClick={() => setColumns(i, [...columns, []], [...widths, 1])}>
                            <LuPlus /> Column
                        </Button>
                    </HStack>
                    <HStack gap={0}>
                        <Button size="2xs" variant="ghost" onClick={() => setPanels(swapped(panels, i, -1))} title="Move up"><LuArrowUp /></Button>
                        <Button size="2xs" variant="ghost" onClick={() => setPanels(swapped(panels, i, 1))} title="Move down"><LuArrowDown /></Button>
                        <Button size="2xs" variant="ghost" onClick={() => setPanels(without(panels, i))} title="Remove the columns and their blocks">
                            <LuX />
                        </Button>
                    </HStack>
                </HStack>
            )}
            {/* one under the other on a narrow page */}
            <Flex gap={4} direction={{ base: 'column', lg: 'row' }} align="stretch">
                {columns.map((blocks, c) => {
                    const setColumn = (next: OverviewBlock[] | null) => next && setColumns(i, replaced(columns, c, next), widths);
                    return (
                        <VStack key={c} flex={{ base: '1', lg: `${widths[c]} 1 0` }} minW={0} align="stretch" gap={4}>
                            {blocks.map((panel, b) => block(panel, `${i}.${c}.${b}`, {
                                editing,
                                onEditor,
                                onMove: (by) => setColumn(swapped(blocks, b, by)),
                                onRemove: () => setColumn(without(blocks, b)),
                                onShift: (by) => {
                                    if (!columns[c + by]) return;
                                    setColumns(i, columns.map((list, k) => {
                                        if (k === c) return without(list, b);
                                        return k === c + by ? [...list, panel] : list;
                                    }), widths);
                                },
                                onChange: (next) => setColumn(replaced(blocks, b, next)),
                            }))}
                            {editing && (
                                <HStack justify="space-between">
                                    <AddButtons files={files} blocks={available} onAdd={(added) => setColumn([...blocks, added])} />
                                    {columns.length > 1 && (
                                        <HStack gap={1} flexShrink={0}>
                                            <NativeSelect.Root size="xs" w="90px" title="Width of the column, relative to the others">
                                                <NativeSelect.Field
                                                    value={String(widths[c])}
                                                    onChange={(e) => setColumns(i, columns, replaced(widths, c, Number(e.target.value)))}
                                                >
                                                    {[...new Set([1, 2, 3, 4, widths[c]])].sort((a, b) => a - b).map((w) => (
                                                        <option key={w} value={w}>width {w}</option>
                                                    ))}
                                                </NativeSelect.Field>
                                            </NativeSelect.Root>
                                            <Button size="2xs" variant="ghost" onClick={() => setColumns(i, without(columns, c), without(widths, c))} title="Remove the column and its blocks">
                                                <LuX /> Column
                                            </Button>
                                        </HStack>
                                    )}
                                </HStack>
                            )}
                        </VStack>
                    );
                })}
            </Flex>
        </Box>
        );
    };

    return (
        <OneRank.Provider value={oneRank}>
        <VStack align="stretch" gap={4}>
            {!panels.length && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    The layout has no panel: add some with Edit, or charts from the Explore data layout.
                </Text>
            )}
            {panels.map((panel, i) => (
                panel.kind === 'columns'
                    ? columnsPanel(panel, i)
                    : block(panel, String(i), {
                        editing,
                        onEditor,
                        onMove: (by) => setPanels(swapped(panels, i, by)),
                        onRemove: () => setPanels(without(panels, i)),
                        onSplit: () => setColumns(i, [[panel], []]),
                        onChange: (next) => setPanels(replaced(panels, i, next)),
                    })
            ))}
            {editing && (
                <AddButtons files={files} blocks={available} onAdd={(added) => setPanels([...panels, added])}>
                    {[2, 3].map((n) => (
                        <Button key={n} size="2xs" variant="outline" onClick={() => setPanels([...panels, { kind: 'columns', columns: Array.from({ length: n }, () => []) }])}>
                            <LuPlus /> {n} columns
                        </Button>
                    ))}
                </AddButtons>
            )}
        </VStack>
        </OneRank.Provider>
    );
};
