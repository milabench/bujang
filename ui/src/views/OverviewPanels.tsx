/** The panels of a job's Overview layout: the log view and the charts, and the bar saying where the layout comes from. */
import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Badge, Box, Button, Card, Code, Dialog, Flex, HStack, Input, NativeSelect, Spinner, Table, Text, VStack, Wrap } from '@chakra-ui/react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { LuArrowDown, LuArrowLeft, LuArrowRight, LuArrowUp, LuChevronDown, LuChevronRight, LuColumns2, LuDownload, LuExternalLink, LuFile, LuFilter, LuFilterX, LuFolder, LuPlus, LuSettings, LuX } from 'react-icons/lu';
import { getJobArtifacts, getJobDataRows, jobArtifactUrl, rowsRefetchInterval } from '../api';
import type { ApiError, CollectionJob, ColumnsPanel, CompareMetric, CompareRuleColor, CompareRuleOp, CompareScale, CompareStat, JobArtifacts, JobData, JobOverviewLayout, OverviewBlock, OverviewLayout, OverviewPanel, StatName, StatsMetric } from '../types';
import { Link } from 'react-router-dom';
import { useBujangPaths } from '../context';
import { NO_JOB_ID } from '../constants';
import { MonacoEditor } from '../components/MonacoEditor';
import { Markdown } from '../components/Markdown';
import { formatSize } from './JobArtifacts';
import { BUILTIN_BLOCK_KINDS, ExtensionBoundary, useBujangExtensions } from '../extensions';
import type { BujangBlockDefinition, ExtensionBlock } from '../extensions';
import { PreviewCompareBody, PreviewRowBody, PreviewSingleBody } from './PreviewBlocks';
import { HealthPanelBody } from './HealthBlock';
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

    // follow the end of the log: on until the user scrolls up, on again at the bottom
    const listRef = useRef<HTMLDivElement>(null);
    const [follow, setFollow] = useState(true);
    useEffect(() => {
        const list = listRef.current;
        if (follow && list) list.scrollTop = list.scrollHeight;
    }, [follow, shown]);
    const onScroll = () => {
        const list = listRef.current;
        if (!list) return;
        const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 8;
        if (atBottom !== follow) setFollow(atBottom);
    };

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
                <Button
                    size="2xs"
                    variant={follow ? 'solid' : 'outline'}
                    {...(follow
                        ? {
                              bg: 'var(--color-primary)',
                              color: 'var(--color-primary-text)',
                              _hover: { bg: 'var(--color-primary-hover)' },
                          }
                        : {
                              borderColor: 'var(--color-border)',
                              color: 'var(--color-text)',
                          })}
                    aria-pressed={follow}
                    onClick={() => setFollow(!follow)}
                    title="Keep the end of the log in view as records arrive (scrolling up stops it, the bottom starts it again)"
                >
                    <LuArrowDown /> follow
                </Button>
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
                    No log records. A job writes them with <Code>bujang.instrumentation.setup_events(attach_logging=True)</Code>.
                </Text>
            )}
            <Box ref={listRef} onScroll={onScroll} maxH="360px" overflowY="auto" fontFamily="mono" fontSize="xs">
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
    busy: 'total over the time from the first start to the last end of these rows (above 100% when they overlap: workers combined)',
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

/** The table rows of a metric: one, or one per value of its `by` fields (but the `combined` ones), the largest total first */
const metricRows = (m: StatsMetric, rows: Record<string, unknown>[], combined: string[] = []): { label: string | null; stats: Stats | null }[] => {
    const by = splitBy(m.by).filter((f) => !combined.includes(f));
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
                refetchInterval: rowsRefetchInterval,
            };
        }),
    });
    const error = results.find((r) => r.error)?.error as ApiError | undefined;
    const rowsOf = (event: string) => results[events.indexOf(event)]?.data;
    const truncated = results.some((r) => (r.data?.length ?? 0) >= ROW_LIMIT);
    // the `by` fields of the metrics: each one can be combined (its values in one row: the workers together)
    const byFields = useMemo(() => [...new Set(metrics.flatMap((m) => splitBy(m.by)))], [metrics]);
    const [combined, setCombined] = useState<string[]>([]);

    return (
        <PanelFrame
            title={panel.title || 'Stats'}
            kind="stats"
            actions={actions}
            onSettings={() => setOpen(true)}
            settingsTitle="Pick the fields of the stats"
            info={<>
                {metrics.length > 0 && byFields.length > 0 && (
                    <HStack gap={1}>
                        <Text>a row per</Text>
                        {byFields.map((field) => {
                            const on = !combined.includes(field);
                            return (
                                <Button
                                    key={field}
                                    size="2xs"
                                    variant={on ? 'solid' : 'outline'}
                                    aria-pressed={on}
                                    onClick={() => setCombined(on ? [...combined, field] : combined.filter((f) => f !== field))}
                                    title={on ? `Combine the values of ${field} in one row` : `A row per value of ${field}`}
                                >
                                    {field}
                                </Button>
                            );
                        })}
                    </HStack>
                )}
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
                                const lines = rows ? metricRows(m, rows, combined) : [{ label: null, stats: null }];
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
        refetchInterval: rowsRefetchInterval,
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
    experiments: 'saved for the experiment',
    groups: 'saved for the group',
    projects: 'saved in the project folder',
    dashboards: 'saved for the dashboard',
};

/** The singular of a collection scope, for the buttons */
const SCOPE_NAME: Record<string, string> = { experiments: 'experiment', groups: 'group', projects: 'project', dashboards: 'dashboard' };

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
    onSave: (target: 'experiment' | 'script' | 'default' | 'collection') => void;
    onDiscard: () => void;
    onReset: () => void;
    /** without its card: inside another bar (the job info bar of the job page) */
    bare?: boolean;
}> = ({ found, source, view, onView, dirty, editing, saving, onEdit, onSave, onDiscard, onReset, bare = false }) => {
    const { keys } = found;
    const collection = keys.collection;
    const saved = source.kind !== 'file' && source.kind !== 'plugin' && source.kind !== 'setting' && source.kind !== 'default';
    const bar = (
                <Wrap gap={2} align="center" justify={bare ? 'flex-end' : 'space-between'}>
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
                                        {entry.label ?? layoutLabel(entry.source)}{i === 0 && !collection ? ' (this job)' : ''}
                                    </option>
                                ))}
                                <option value="explore">Explore data</option>
                            </NativeSelect.Field>
                            <NativeSelect.Indicator />
                        </NativeSelect.Root>
                        <Text color="var(--color-text-muted)">
                            {view === 'job'
                                ? <>{SOURCE_TEXT[source.kind]} {source.name && <Code>{source.name}</Code>}</>
                                : collection
                                    ? 'plot the data of the jobs, and add the charts to the layout'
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
                        {dirty && collection && (
                            <>
                                <Button size="xs" variant="outline" loading={saving} onClick={() => onSave('collection')}
                                    title={collection.scope === 'projects'
                                        ? 'Saved in the project folder: layouts/overview.yaml, versioned with the code'
                                        : `The Overview of this ${SCOPE_NAME[collection.scope]}`}>
                                    Save for {SCOPE_NAME[collection.scope]} <Code ml={1}>{collection.key}</Code>
                                </Button>
                                <Button size="xs" variant="ghost" onClick={onDiscard}>Discard</Button>
                            </>
                        )}
                        {dirty && !collection && (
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
    );
    if (bare) return bar;
    return (
        <Card.Root {...cardProps}>
            <Card.Body py={2}>
                {bar}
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

/** A block of an extension (its kind registered with defineBujangExtension), in the frame of the others */
const ExtensionPanel: React.FC<{
    jrJobId: string;
    files: JobData['files'];
    panel: ExtensionBlock;
    definition: BujangBlockDefinition;
    actions: BlockActions;
}> = ({ jrJobId, files, panel, definition, actions }) => {
    const [open, setOpen] = useEditor(actions.onEditor);
    const { render: Render, editor: Editor } = definition;
    const props = {
        jobId: jrJobId,
        files,
        block: panel,
        editing: actions.editing,
        onChange: (next: ExtensionBlock) => actions.onChange(next as unknown as OverviewBlock),
    };
    return (
        <PanelFrame
            title={panel.title || definition.label}
            kind={definition.label}
            actions={actions}
            onSettings={Editor ? () => setOpen(!open) : undefined}
            settingsTitle={`Settings of the ${definition.label} block`}
        >
            <ExtensionBoundary name={`block ${panel.kind}`}>
                {Editor && open ? <Editor {...props} onClose={() => setOpen(false)} /> : <Render {...props} />}
            </ExtensionBoundary>
        </PanelFrame>
    );
};

/** A block whose kind no extension of this page knows: kept in the layout, not drawn */
const UnknownPanel: React.FC<{ panel: { kind: string; title?: string }; actions: BlockActions }> = ({ panel, actions }) => (
    <PanelFrame title={panel.title || panel.kind} kind={panel.kind} actions={actions}>
        <Text fontSize="sm" color="var(--color-text-muted)">
            No UI extension draws blocks of kind <Code>{panel.kind}</Code> here: install the one that adds it.
        </Text>
    </PanelFrame>
);

const AddButtons: React.FC<{ files: JobData['files']; blocks: OverviewBlock[]; onAdd: (block: OverviewBlock) => void; children?: React.ReactNode }> = ({ files, blocks, onAdd, children }) => {
    const extensions = useBujangExtensions();
    return (
    <Wrap gap={1}>
        <Button size="2xs" variant="outline" onClick={() => onAdd(newChart(files))}><LuPlus /> Vega-Lite</Button>
        {blocks.map((block) => (
            <Button key={block.title} size="2xs" variant="outline" onClick={() => onAdd(block)}>
                <LuPlus /> {block.title}
            </Button>
        ))}
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'section', title: 'New Section' })}><LuPlus /> Section</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'text', text: 'What this shows, and what to look for.' })}><LuPlus /> Text</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'health', title: 'Run Health' })}><LuPlus /> Health</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'preview-row', title: 'Previews', step: 'latest', scale: 55 })}><LuPlus /> Preview Row</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'preview', title: 'Preview', step: 'latest', scale: 65 })}><LuPlus /> Preview</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'preview-compare', title: 'Before / After Preview', stepA: 'earliest', stepB: 'latest', scale: 65 })}><LuPlus /> Compare Preview</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'artifacts', title: 'Artifacts' })}><LuPlus /> Artifacts</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'files', title: 'Files' })}><LuPlus /> Files</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'stats', title: 'Stats' })}><LuPlus /> Stats</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'compare', title: 'Jobs' })}><LuPlus /> Compare</Button>
        <Button size="2xs" variant="outline" onClick={() => onAdd({ kind: 'logs', title: 'Logs' })}><LuPlus /> Logs</Button>
        {[...extensions.blocks.values()].map((def) => (
            <Button
                key={`ext:${def.kind}`}
                size="2xs"
                variant="outline"
                onClick={() => onAdd((def.create ? def.create(files) : { kind: def.kind, title: def.label }) as unknown as OverviewBlock)}
            >
                <LuPlus /> {def.label}
            </Button>
        ))}
        {children}
    </Wrap>
    );
};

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
    const extensions = useBujangExtensions();
    const [collapsedSections, setCollapsedSections] = useState<Record<number, boolean>>({});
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
        const kind = (panel as { kind: string }).kind;
        if (!(BUILTIN_BLOCK_KINDS as readonly string[]).includes(kind)) {
            const definition = extensions.blocks.get(kind);
            return definition
                ? <ExtensionPanel key={id} jrJobId={jrJobId} files={files} panel={panel as unknown as ExtensionBlock} definition={definition} actions={actions} />
                : <UnknownPanel key={id} panel={panel as { kind: string; title?: string }} actions={actions} />;
        }
        if (panel.kind === 'health') {
            return (
                <PanelFrame key={id} title={panel.title || 'Run Health'} kind="health" actions={actions}>
                    <HealthPanelBody jrJobId={jrJobId} />
                </PanelFrame>
            );
        }
        if (panel.kind === 'preview-compare') {
            return (
                <PanelFrame key={id} title={panel.title || 'Before / After Preview'} kind="preview-compare" actions={actions}>
                    <PreviewCompareBody
                        jrJobId={jrJobId}
                        view={panel.view}
                        stepA={panel.stepA}
                        stepB={panel.stepB}
                        scale={panel.scale}
                        glob={panel.glob}
                        folder={panel.folder}
                        title={panel.title}
                        editing={actions.editing}
                        onChange={(patch) => actions.onChange({ ...panel, ...patch })}
                    />
                </PanelFrame>
            );
        }
        if (panel.kind === 'section') {
            return (
                <Box key={id} pt={2} pb={1} borderBottom="1px solid var(--color-border)">
                    <HStack justify="space-between" align="center" gap={2}>
                        <Box>
                            <Text fontSize="sm" fontWeight="bold" letterSpacing="wide" textTransform="uppercase" color="var(--color-text)">
                                {panel.title || 'Section'}
                            </Text>
                            {panel.subtitle && <Text fontSize="xs" color="var(--color-text-muted)">{panel.subtitle}</Text>}
                        </Box>
                        {actions.editing && (
                            <HStack gap={0}>
                                <Button size="2xs" variant="ghost" onClick={() => actions.onMove(-1)} title="Move up"><LuArrowUp /></Button>
                                <Button size="2xs" variant="ghost" onClick={() => actions.onMove(1)} title="Move down"><LuArrowDown /></Button>
                                <Button size="2xs" variant="ghost" onClick={actions.onRemove} title="Remove"><LuX /></Button>
                            </HStack>
                        )}
                    </HStack>
                </Box>
            );
        }
        if (panel.kind === 'text') {
            // Prose, not a chart: no frame, no `text` badge, nothing to fetch. A report reads as a
            // report only if its paragraphs do not each sit in their own card.
            return (
                <Box key={id} py={1}>
                    {panel.title && (
                        <Text fontSize="sm" fontWeight="bold" mb={1} color="var(--color-text)">{panel.title}</Text>
                    )}
                    <Markdown>{panel.text || ''}</Markdown>
                    {actions.editing && (
                        <HStack gap={0} mt={1}>
                            <Button size="2xs" variant="ghost" onClick={() => actions.onMove(-1)} title="Move up"><LuArrowUp /></Button>
                            <Button size="2xs" variant="ghost" onClick={() => actions.onMove(1)} title="Move down"><LuArrowDown /></Button>
                            <Button size="2xs" variant="ghost" onClick={actions.onRemove} title="Remove"><LuX /></Button>
                        </HStack>
                    )}
                </Box>
            );
        }
        if (panel.kind === 'preview-row') {
            return (
                <PanelFrame key={id} title={panel.title || 'Previews'} kind="preview-row" actions={actions}>
                    <PreviewRowBody
                        jrJobId={jrJobId}
                        step={panel.step}
                        scale={panel.scale}
                        glob={panel.glob}
                        views={panel.views}
                        folder={panel.folder}
                        title={panel.title}
                        editing={actions.editing}
                        onChange={(patch) => actions.onChange({ ...panel, ...patch })}
                    />
                </PanelFrame>
            );
        }
        if (panel.kind === 'preview') {
            return (
                <PanelFrame key={id} title={panel.title || 'Preview'} kind="preview" actions={actions}>
                    <PreviewSingleBody
                        jrJobId={jrJobId}
                        view={panel.view}
                        viewIndex={panel.viewIndex}
                        step={panel.step}
                        scale={panel.scale}
                        glob={panel.glob}
                        folder={panel.folder}
                        title={panel.title}
                        editing={actions.editing}
                        onChange={(patch) => actions.onChange({ ...panel, ...patch })}
                    />
                </PanelFrame>
            );
        }
        if (panel.kind === 'artifacts') {
            return <ArtifactPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
        }
        if (panel.kind === 'stats') {
            return <StatsPanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
        }
        if (panel.kind === 'compare') {
            return <ComparePanel key={id} jrJobId={jrJobId} files={files} panel={panel} actions={actions} />;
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
            {(() => {
                let hidden = false;
                return panels.map((panel, i) => {
                    if (panel.kind === 'section') {
                        const isCollapsed = !editing && (collapsedSections[i] ?? !!panel.collapsed);
                        hidden = isCollapsed;
                        return (
                            <Box
                                key={`section-${i}`}
                                pt={i === 0 ? 0 : 2}
                                pb={1.5}
                                borderBottom="1px solid var(--color-border)"
                            >
                                <HStack justify="space-between" align="center" gap={2} wrap="wrap">
                                    {editing ? (
                                        <HStack gap={2} flex={1} wrap="wrap">
                                            <Input
                                                size="xs"
                                                w="220px"
                                                fontWeight="bold"
                                                placeholder="Section title"
                                                value={panel.title ?? ''}
                                                onChange={(e) => setPanels(replaced(panels, i, { ...panel, title: e.target.value }))}
                                            />
                                            <Input
                                                size="xs"
                                                flex={1}
                                                minW="200px"
                                                placeholder="Optional subtitle"
                                                value={panel.subtitle ?? ''}
                                                onChange={(e) => setPanels(replaced(panels, i, { ...panel, subtitle: e.target.value || undefined }))}
                                            />
                                        </HStack>
                                    ) : (
                                        <HStack
                                            gap={2}
                                            cursor="pointer"
                                            userSelect="none"
                                            onClick={() => setCollapsedSections((prev) => ({ ...prev, [i]: !isCollapsed }))}
                                        >
                                            <Text fontSize="xs" color="var(--color-text-muted)">
                                                {isCollapsed ? '▸' : '▾'}
                                            </Text>
                                            <Text fontSize="sm" fontWeight="bold" letterSpacing="wide" textTransform="uppercase" color="var(--color-text)">
                                                {panel.title || 'Section'}
                                            </Text>
                                            {panel.subtitle && (
                                                <Text fontSize="xs" color="var(--color-text-muted)">
                                                    · {panel.subtitle}
                                                </Text>
                                            )}
                                        </HStack>
                                    )}
                                    {editing && (
                                        <HStack gap={0}>
                                            <Button size="2xs" variant="ghost" onClick={() => setPanels(swapped(panels, i, -1))} title="Move up"><LuArrowUp /></Button>
                                            <Button size="2xs" variant="ghost" onClick={() => setPanels(swapped(panels, i, 1))} title="Move down"><LuArrowDown /></Button>
                                            <Button size="2xs" variant="ghost" onClick={() => setPanels(without(panels, i))} title="Remove section header"><LuX /></Button>
                                        </HStack>
                                    )}
                                </HStack>
                            </Box>
                        );
                    }
                    if (hidden) return null;
                    return panel.kind === 'columns'
                        ? columnsPanel(panel, i)
                        : block(panel, String(i), {
                            editing,
                            onEditor,
                            onMove: (by) => setPanels(swapped(panels, i, by)),
                            onRemove: () => setPanels(without(panels, i)),
                            onSplit: () => setColumns(i, [[panel], []]),
                            onChange: (next) => setPanels(replaced(panels, i, next)),
                        });
                });
            })()}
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


/** The jobs of a collection Overview (experiment, group, project), given by its page to the compare blocks */
export const CollectionJobs = createContext<CollectionJob[] | null>(null);

export const COMPARE_STATS: CompareStat[] = ['last', 'first', 'min', 'max', 'mean', 'count'];

/** The statistic of the values of a field, in the order of the rows */
const compareStat = (values: number[], stat: CompareStat): number | null => {
    if (!values.length) return stat === 'count' ? 0 : null;
    switch (stat) {
        case 'first': return values[0];
        case 'min': return Math.min(...values);
        case 'max': return Math.max(...values);
        case 'mean': return values.reduce((a, b) => a + b, 0) / values.length;
        case 'count': return values.length;
        default: return values[values.length - 1];
    }
};

const argText = (value: unknown) => (value === undefined || value === null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value));

const STATE_COLORS: Record<string, string> = { COMPLETED: 'green', RUNNING: 'blue', PENDING: 'yellow', FAILED: 'red', CANCELLED: 'gray', TIMEOUT: 'orange' };

/** The arguments bujang sets itself (label, pipeline, project): not the script's, left out of the argument columns */
const isBujangArg = (name: string) => name.startsWith('BUJANG_') || name.startsWith('JR_');
const STEP_ARG = 'BUJANG_PIPELINE_STEP';

/** The short unique part of a job id: its `_<8 characters>` suffix */
const shortId = (id: string) => /_([0-9a-z]{8})$/i.exec(id)?.[1] ?? id;

/** A column filter: `>0.9`, `<=3`, `!=0`, `=64`, `1..5` (on numbers), `!text` (does not contain), else contains */
const matchesFilter = (filter: string, text: string, num: number | null): boolean => {
    const f = filter.trim();
    if (!f) return true;
    const range = /^(-?[\d.e+-]+)\s*\.\.\s*(-?[\d.e+-]+)$/i.exec(f);
    if (range && Number.isFinite(Number(range[1])) && Number.isFinite(Number(range[2]))) {
        return num !== null && num >= Number(range[1]) && num <= Number(range[2]);
    }
    const cmp = /^(>=|<=|!=|==|=|>|<)\s*(.+)$/.exec(f);
    if (cmp) {
        const ref = Number(cmp[2]);
        if (Number.isFinite(ref) && num !== null) return ruleMatches(cmp[1] === '=' ? '==' : (cmp[1] as CompareRuleOp), ref, num);
        if (cmp[1] === '=' || cmp[1] === '==') return text.toLowerCase() === cmp[2].trim().toLowerCase();
        if (cmp[1] === '!=') return text.toLowerCase() !== cmp[2].trim().toLowerCase();
        return false;
    }
    if (f.startsWith('!')) return !text.toLowerCase().includes(f.slice(1).toLowerCase());
    return text.toLowerCase().includes(f.toLowerCase());
};

export const COMPARE_OPS: CompareRuleOp[] = ['<', '<=', '>', '>=', '==', '!='];
export const COMPARE_COLORS: CompareRuleColor[] = ['good', 'bad', 'warn', 'info'];

const ruleMatches = (op: CompareRuleOp, ref: number, v: number) => {
    switch (op) {
        case '<': return v < ref;
        case '<=': return v <= ref;
        case '>': return v > ref;
        case '>=': return v >= ref;
        case '==': return v === ref;
        default: return v !== ref;
    }
};

const RULE_COLORS: Record<CompareRuleColor, string> = {
    good: 'var(--color-status-completed)',
    bad: 'var(--color-status-failed)',
    warn: 'var(--color-status-pending)',
    info: 'var(--color-status-running)',
};
const tint = (color: string, percent = 30) => `color-mix(in srgb, ${color} ${percent}%, transparent)`;

/** The background of a metric cell: the first rule it matches, else its place on the column's color scale */
const cellFormat = (m: CompareMetric, v: number | null, range: { min: number; max: number } | null): { bg?: string; best?: boolean } => {
    if (v === null) return {};
    const rule = (m.rules ?? []).find((r) => ruleMatches(r.op, r.value, v));
    if (rule) return { bg: tint(RULE_COLORS[rule.color]) };
    if (!m.scale || !range) return {};
    const best = m.scale === 'higher' ? v === range.max : v === range.min;
    if (range.max === range.min) return { best };
    const t = (v - range.min) / (range.max - range.min);
    const good = Math.round(100 * (m.scale === 'higher' ? t : 1 - t));
    return { bg: tint(`color-mix(in srgb, ${RULE_COLORS.good} ${good}%, ${RULE_COLORS.bad})`, 35), best };
};

interface CompareRow {
    key: string;
    job: CollectionJob | null;
    stats: (number | null)[];
}

/** A column of the compare table: its text (filter, sort), its number (filter, sort), its cell */
interface CompareColumn {
    key: string;
    label: React.ReactNode;
    help: string;
    end?: boolean;
    text: (r: CompareRow) => string;
    num: (r: CompareRow) => number | null;
    cell: (r: CompareRow) => React.ReactNode;
    cellProps?: (r: CompareRow) => Record<string, unknown>;
}

const numberOf = (text: string): number | null => {
    const n = Number(text);
    return text !== '' && Number.isFinite(n) ? n : null;
};

/**
 * A row per job (`_job` of the rows; per file in a job's Overview): its short id, label, state and pipeline
 * step, the arguments of its script, then a statistic of each metric (the last loss, the best one, ...)
 * with its conditional formatting. Sorted by a click on a column, filtered by the inputs under the header.
 */
export const ComparePanel: React.FC<PanelProps<'compare'>> = ({ jrJobId, files, panel, actions }) => {
    const paths = useBujangPaths();
    const jobs = useContext(CollectionJobs);
    const metrics = useMemo(() => panel.metrics ?? [], [panel.metrics]);
    const queryFiles = useQueryFiles(files);
    const [open, setOpen] = useEditor(actions.onEditor);
    const events = useMemo(() => [...new Set(metrics.map((m) => m.event))], [metrics]);
    const results = useQueries({
        queries: events.map((event) => {
            const query = {
                files: queryFiles,
                events: event ? [event] : undefined,
                fields: [...new Set(metrics.filter((m) => m.event === event).map((m) => m.field))],
                limit: ROW_LIMIT,
            };
            return {
                queryKey: ['bujang-job-data-rows', jrJobId, query],
                queryFn: () => getJobDataRows(jrJobId, query),
                staleTime: 30_000,
                refetchInterval: rowsRefetchInterval,
            };
        }),
    });
    const error = results.find((r) => r.error)?.error as ApiError | undefined;
    const truncated = results.some((r) => (r.data?.length ?? 0) >= ROW_LIMIT);

    // per job (or file), per metric: the values in the order of the rows
    const keyOf = (row: Record<string, unknown>) => String(row._job ?? row._file ?? '');
    const values = useMemo(() => {
        const out = new Map<string, number[][]>();
        metrics.forEach((m, i) => {
            const rows = results[events.indexOf(m.event)]?.data ?? [];
            for (const row of rows) {
                const v = row[m.field];
                if (typeof v !== 'number' || !Number.isFinite(v)) continue;
                const key = keyOf(row);
                if (!out.has(key)) out.set(key, metrics.map(() => []));
                out.get(key)![i].push(v);
            }
        });
        return out;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [metrics, events, ...results.map((r) => r.data)]);

    // the rows: the jobs of the collection, else what the data has
    const rows = useMemo((): CompareRow[] => {
        const list: { key: string; job: CollectionJob | null }[] = jobs
            ? jobs.map((j) => ({ key: j.jr_job_id, job: j }))
            : [...values.keys()].sort().map((key) => ({ key, job: null }));
        return list.map(({ key, job }) => ({
            key,
            job,
            stats: metrics.map((m, i) => compareStat(values.get(key)?.[i] ?? [], m.stat ?? 'last')),
        }));
    }, [jobs, values, metrics]);

    // the arguments shown: the panel's, else the script's ones that differ between the jobs
    const argNames = useMemo(() => {
        if (panel.args?.length) return panel.args;
        if (!jobs?.length) return [];
        const names = [...new Set(jobs.flatMap((j) => Object.keys(j.args || {})))].filter((n) => !isBujangArg(n)).sort();
        const differ = names.filter((n) => new Set(jobs.map((j) => argText(j.args?.[n]))).size > 1);
        return jobs.length > 1 ? differ : names;
    }, [panel.args, jobs]);
    const hasSteps = useMemo(() => !!jobs?.some((j) => j.args?.[STEP_ARG] !== undefined), [jobs]);

    // the color scale of each metric: its range over the rows
    const ranges = useMemo(() => metrics.map((m, i) => {
        if (!m.scale) return null;
        const vs = rows.map((r) => r.stats[i]).filter((v): v is number => v !== null);
        return vs.length ? { min: Math.min(...vs), max: Math.max(...vs) } : null;
    }), [metrics, rows]);

    const columns = useMemo((): CompareColumn[] => {
        const id = (r: CompareRow) => (r.job ? shortId(r.job.jr_job_id) : r.key);
        const cols: CompareColumn[] = [{
            key: 'id',
            label: jobs ? 'id' : 'file',
            help: jobs ? 'the unique part of the job id' : 'the data file',
            text: id,
            num: () => null,
            cell: (r) => (r.job
                ? <Link to={paths.jobLogs(NO_JOB_ID, r.job.jr_job_id)} title={r.job.jr_job_id}><Text as="span" fontFamily="mono">{id(r)}</Text></Link>
                : <Text as="span" fontFamily="mono">{r.key}</Text>),
        }];
        if (jobs) {
            cols.push({
                key: 'job',
                label: 'job',
                help: 'its label (BUJANG_JOB_LABEL), else its id',
                text: (r) => r.job?.label || r.key,
                num: () => null,
                cell: (r) => <Text as="span" title={r.job?.jr_job_id}>{r.job?.label || r.key}</Text>,
            }, {
                key: 'state',
                label: 'state',
                help: 'its Slurm state',
                text: (r) => r.job?.state ?? '',
                num: () => null,
                cell: (r) => <Badge size="xs" colorPalette={STATE_COLORS[r.job?.state ?? ''] ?? 'gray'}>{r.job?.state}</Badge>,
            });
        }
        if (hasSteps) {
            const step = (r: CompareRow) => argText(r.job?.args?.[STEP_ARG]);
            cols.push({
                key: 'step',
                label: 'step',
                help: `its pipeline step (${STEP_ARG})`,
                text: step,
                num: () => null,
                cell: (r) => <Text as="span" fontFamily="mono">{step(r)}</Text>,
            });
        }
        for (const n of argNames) {
            const text = (r: CompareRow) => argText(r.job?.args?.[n]);
            cols.push({
                key: `a:${n}`,
                label: <Text as="span" fontFamily="mono">{n}</Text>,
                help: `argument ${n}`,
                text,
                num: (r) => numberOf(text(r)),
                cell: (r) => <Text as="span" fontFamily="mono">{text(r)}</Text>,
            });
        }
        metrics.forEach((m, i) => {
            const value = (r: CompareRow) => r.stats[i];
            cols.push({
                key: `m:${i}`,
                label: m.title || `${m.stat ?? 'last'} ${m.field}`,
                help: `${m.stat ?? 'last'} ${m.field} of the ${m.event || 'records'} rows`,
                end: true,
                text: (r) => (value(r) === null ? '' : formatStat(value(r)!)),
                num: value,
                cell: (r) => {
                    const v = value(r);
                    const { best } = cellFormat(m, v, ranges[i]);
                    return <Text as="span" fontWeight={best ? 'bold' : undefined}>{v === null ? '—' : formatStat(v)}</Text>;
                },
                cellProps: (r) => {
                    const { bg } = cellFormat(m, value(r), ranges[i]);
                    return bg ? { style: { background: bg } } : {};
                },
            });
        });
        return cols;
    }, [jobs, hasSteps, argNames, metrics, ranges, paths]);

    const [filters, setFilters] = useState<Record<string, string>>({});
    const [showFilters, setShowFilters] = useState(true);
    const filtering = Object.values(filters).some((f) => f.trim());
    const filtered = useMemo(() => rows.filter((r) => columns.every((c) => matchesFilter(filters[c.key] ?? '', c.text(r), c.num(r)))), [rows, columns, filters]);

    const [sort, setSort] = useState<{ col: string; desc: boolean } | null>(null);
    const sorted = useMemo(() => {
        const col = sort && columns.find((c) => c.key === sort.col);
        if (!sort || !col) return filtered;
        const value = (r: CompareRow): string | number => col.num(r) ?? col.text(r);
        return [...filtered].sort((a, b) => {
            const x = value(a);
            const y = value(b);
            if (x === '') return 1;
            if (y === '') return -1;
            const c = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
            return sort.desc ? -c : c;
        });
    }, [filtered, sort, columns]);

    return (
        <PanelFrame
            title={panel.title || 'Jobs'}
            kind="compare"
            actions={actions}
            onSettings={() => setOpen(true)}
            settingsTitle="Pick the metrics, the arguments and their formatting"
            info={<>
                {results.some((r) => r.isFetching) && <Spinner size="xs" />}
                <Text>{filtering ? `${filtered.length} of ` : ''}{rows.length} {jobs ? 'jobs' : 'files'}</Text>
                {truncated && <Text>first {ROW_LIMIT} rows only</Text>}
                <Button size="2xs" variant={showFilters ? 'subtle' : 'ghost'} onClick={() => setShowFilters((s) => !s)}
                    title={showFilters ? 'Hide the filters' : 'Filter the rows'} aria-pressed={showFilters}>
                    <LuFilter />
                </Button>
                {filtering && (
                    <Button size="2xs" variant="ghost" onClick={() => setFilters({})} title="Clear the filters"><LuFilterX /></Button>
                )}
            </>}
        >
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            <Box overflowX="auto" maxH="560px" overflowY="auto">
                <Table.Root size="sm" variant="line" stickyHeader>
                    <Table.Header>
                        <Table.Row>
                            {columns.map((c) => (
                                <Table.ColumnHeader
                                    key={c.key}
                                    textAlign={c.end ? 'end' : undefined}
                                    cursor="pointer"
                                    title={`${c.help}: click to sort`}
                                    onClick={() => setSort((s) => (s?.col === c.key ? (s.desc ? null : { col: c.key, desc: true }) : { col: c.key, desc: false }))}
                                    whiteSpace="nowrap"
                                >
                                    {c.label}{sort?.col === c.key ? (sort.desc ? ' ↓' : ' ↑') : ''}
                                </Table.ColumnHeader>
                            ))}
                        </Table.Row>
                        {showFilters && (
                            <Table.Row>
                                {columns.map((c) => (
                                    <Table.ColumnHeader key={c.key} py={1} px={1} fontWeight="normal">
                                        <Input
                                            size="2xs"
                                            minW="60px"
                                            fontFamily="mono"
                                            textAlign={c.end ? 'end' : undefined}
                                            value={filters[c.key] ?? ''}
                                            placeholder={c.end || c.key.startsWith('a:') ? '>0, 1..5' : 'filter'}
                                            title="contains a text (!text: does not); on numbers: >0.9, <=3, =64, !=0, 1..5"
                                            onChange={(e) => setFilters((f) => ({ ...f, [c.key]: e.target.value }))}
                                        />
                                    </Table.ColumnHeader>
                                ))}
                            </Table.Row>
                        )}
                    </Table.Header>
                    <Table.Body>
                        {sorted.map((r) => (
                            <Table.Row key={r.key}>
                                {columns.map((c) => (
                                    <Table.Cell
                                        key={c.key}
                                        fontSize="xs"
                                        whiteSpace="nowrap"
                                        textAlign={c.end ? 'end' : undefined}
                                        fontFamily={c.end ? 'mono' : undefined}
                                        {...(c.cellProps?.(r) ?? {})}
                                    >
                                        {c.cell(r)}
                                    </Table.Cell>
                                ))}
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
            </Box>
            {!metrics.length && (
                <HStack gap={3} mt={2}>
                    <Text fontSize="sm" color="var(--color-text-muted)">No metric picked.</Text>
                    <Button size="xs" variant="outline" onClick={() => setOpen(true)}><LuSettings /> Configure</Button>
                </HStack>
            )}
            {open && (
                <CompareEditor
                    files={files}
                    panel={panel}
                    onClose={() => setOpen(false)}
                    onApply={(next) => { setOpen(false); actions.onChange(next); }}
                />
            )}
        </PanelFrame>
    );
};

/** A metric of the editor: its rules' values are the text typed */
type EditMetric = Omit<CompareMetric, 'rules'> & { rules: { op: CompareRuleOp; value: string; color: CompareRuleColor }[] };

/** The metrics, arguments and conditional formatting of a compare block (its gear) */
const CompareEditor: React.FC<{
    files: JobData['files'];
    panel: Extract<OverviewBlock, { kind: 'compare' }>;
    onClose: () => void;
    onApply: (panel: OverviewBlock) => void;
}> = ({ files, panel, onClose, onApply }) => {
    const [title, setTitle] = useState(panel.title ?? '');
    const [metrics, setMetrics] = useState<EditMetric[]>(
        (panel.metrics ?? []).map((m) => ({ ...m, rules: (m.rules ?? []).map((r) => ({ ...r, value: String(r.value) })) })),
    );
    const [args, setArgs] = useState((panel.args ?? []).join(', '));
    const events = useMemo(
        () => [...new Set(files.flatMap((f) => (f.events || []).filter((e) => e.role === 'metric').map((e) => e.event)))],
        [files],
    );
    const numberFields = (event: string) => mergeFields(files, event).filter((f) => f.type === 'number').map((f) => f.name);
    const set = (i: number, patch: Partial<EditMetric>) => setMetrics((list) => list.map((m, k) => (k === i ? { ...m, ...patch } : m)));
    const setRule = (i: number, j: number, patch: Partial<EditMetric['rules'][number]>) =>
        set(i, { rules: metrics[i].rules.map((r, k) => (k === j ? { ...r, ...patch } : r)) });
    const add = () => {
        const event = events[0] ?? '';
        setMetrics((list) => [...list, { event, field: numberFields(event)[0] ?? '', stat: 'last', rules: [] }]);
    };
    const apply = () => {
        const names = args.split(',').map((a) => a.trim()).filter(Boolean);
        onApply({
            kind: 'compare',
            ...(title ? { title } : {}),
            metrics: metrics.filter((m) => m.field).map(({ title: t, scale, rules, ...rest }): CompareMetric => {
                const kept = rules
                    .filter((r) => r.value.trim() !== '' && Number.isFinite(Number(r.value)))
                    .map((r) => ({ ...r, value: Number(r.value) }));
                return { ...rest, ...(t ? { title: t } : {}), ...(scale ? { scale } : {}), ...(kept.length ? { rules: kept } : {}) };
            }),
            ...(names.length ? { args: names } : {}),
        });
    };
    const select = (value: string, options: string[], onChange: (v: string) => void, w = '150px', label?: (o: string) => string) => (
        <NativeSelect.Root size="xs" w={w}>
            <NativeSelect.Field value={value} onChange={(e) => onChange(e.target.value)}>
                {[...new Set([value, ...options])].map((o) => <option key={o} value={o}>{label ? label(o) : o || '(records)'}</option>)}
            </NativeSelect.Field>
        </NativeSelect.Root>
    );
    const scaleLabel = (o: string) => (o === 'higher' ? 'scale: higher is better' : o === 'lower' ? 'scale: lower is better' : 'no color scale');
    return (
        <Dialog.Root open onOpenChange={(e) => !e.open && onClose()} size="xl">
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content bg="var(--color-bg-card)" color="var(--color-text)">
                    <Dialog.Header><Dialog.Title>Compare the jobs</Dialog.Title></Dialog.Header>
                    <Dialog.Body>
                        <VStack align="stretch" gap={3} fontSize="sm">
                            <HStack gap={2}>
                                <Text w="90px">Title</Text>
                                <Input size="xs" value={title} placeholder="Jobs" onChange={(e) => setTitle(e.target.value)} />
                            </HStack>
                            <HStack gap={2} align="start">
                                <Text w="90px">Arguments</Text>
                                <VStack align="stretch" flex={1} gap={1}>
                                    <Input size="xs" fontFamily="mono" value={args} placeholder="the ones that differ between the jobs"
                                        onChange={(e) => setArgs(e.target.value)} />
                                    <Text fontSize="xs" color="var(--color-text-muted)">
                                        comma separated names (LR, BATCH_SIZE); empty: the script's ones that differ (the BUJANG_* ones are
                                        the id, job and step columns)
                                    </Text>
                                </VStack>
                            </HStack>
                            <Text fontWeight="semibold">Metrics</Text>
                            {metrics.map((m, i) => (
                                <VStack key={i} align="stretch" gap={1} p={2} border="1px solid" borderColor="var(--color-border)" borderRadius="md">
                                    <HStack gap={2} wrap="wrap">
                                        {select(m.stat ?? 'last', COMPARE_STATS, (v) => set(i, { stat: v as CompareStat }), '90px')}
                                        {select(m.field, numberFields(m.event), (v) => set(i, { field: v }))}
                                        <Text color="var(--color-text-muted)">of</Text>
                                        {select(m.event, events, (v) => set(i, { event: v, field: numberFields(v)[0] ?? '' }))}
                                        <Input size="xs" w="130px" placeholder="column title" value={m.title ?? ''} onChange={(e) => set(i, { title: e.target.value })} />
                                        <Button size="2xs" variant="ghost" onClick={() => setMetrics((list) => without(list, i))} title="Remove"><LuX /></Button>
                                    </HStack>
                                    <HStack gap={2} wrap="wrap">
                                        <Text fontSize="xs" color="var(--color-text-muted)" w="70px">Format</Text>
                                        {select(m.scale ?? '', ['', 'higher', 'lower'], (v) => set(i, { scale: (v || undefined) as CompareScale | undefined }), '190px', scaleLabel)}
                                        <Button size="2xs" variant="outline" disabled={m.rules.length >= 10}
                                            onClick={() => set(i, { rules: [...m.rules, { op: '>', value: '', color: 'good' }] })}>
                                            <LuPlus /> Rule
                                        </Button>
                                    </HStack>
                                    {m.rules.map((r, j) => (
                                        <HStack key={j} gap={2} pl="78px">
                                            <Text fontSize="xs" color="var(--color-text-muted)">value</Text>
                                            {select(r.op, COMPARE_OPS, (v) => setRule(i, j, { op: v as CompareRuleOp }), '70px')}
                                            <Input size="xs" w="100px" fontFamily="mono" value={r.value} placeholder="number"
                                                onChange={(e) => setRule(i, j, { value: e.target.value })} />
                                            {select(r.color, COMPARE_COLORS, (v) => setRule(i, j, { color: v as CompareRuleColor }), '90px')}
                                            <Box w="14px" h="14px" borderRadius="sm" style={{ background: tint(RULE_COLORS[r.color], 60) }} />
                                            <Button size="2xs" variant="ghost" title="Remove the rule"
                                                onClick={() => set(i, { rules: without(m.rules, j) })}><LuX /></Button>
                                        </HStack>
                                    ))}
                                </VStack>
                            ))}
                            <Button size="xs" variant="outline" alignSelf="start" onClick={add} disabled={!events.length}><LuPlus /> Metric</Button>
                            <Text fontSize="xs" color="var(--color-text-muted)">
                                The first rule a value matches colors its cell; else the color scale does, from red to green (the best value in bold).
                            </Text>
                        </VStack>
                    </Dialog.Body>
                    <Dialog.Footer>
                        <Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button>
                        <Button size="sm" colorPalette="blue" onClick={apply}>Apply</Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};
