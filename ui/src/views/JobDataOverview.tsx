import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
    Alert,
    Badge,
    Box,
    Button,
    Card,
    Checkbox,
    Code,
    Flex,
    HStack,
    NativeSelect,
    Spinner,
    Table,
    Text,
    VStack,
    Wrap,
} from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuPlus, LuRefreshCw } from 'react-icons/lu';
import {
    getJobData,
    getJobDataRows,
    rowsRefetchInterval,
    getJobOverviewLayout,
    saveOverviewLayout,
    updateSettings,
} from '../api';
import type { ApiError, JobData, JobDataField, JobOverviewLayout, OverviewBlock, OverviewLayout } from '../types';
import { toaster } from '../toast';
import {
    AGGREGATES,
    type Builder,
    EMPTY_BUILDER,
    FILE_FIELDS,
    MARKS,
    ROLE_ORDER,
    ROW_LIMIT,
    SkipInput,
    fileRanks,
    skipFirst,
    VegaChart,
    buildSpec,
    filesWithEvent,
    guessBuilder,
    mergeFields,
    panelOfBuilder,
    specFields,
} from './dataCharts';
import { CollectionJobs, LayoutBar, LayoutPanels, layoutKeyOf, type OverviewView } from './OverviewPanels';

const FieldSelect: React.FC<{
    label: string;
    value: string;
    onChange: (value: string) => void;
    fields: JobDataField[];
    allowEmpty?: boolean;
}> = ({ label, value, onChange, fields, allowEmpty = true }) => (
    <VStack align="stretch" gap={0}>
        <Text fontSize="xs" color="var(--color-text-muted)">{label}</Text>
        <NativeSelect.Root size="sm" w="190px">
            <NativeSelect.Field value={value} onChange={(e) => onChange(e.target.value)}>
                {allowEmpty && <option value="">—</option>}
                {fields.map((f) => (
                    <option key={f.name} value={f.name}>{f.name} ({f.type})</option>
                ))}
            </NativeSelect.Field>
            <NativeSelect.Indicator />
        </NativeSelect.Root>
    </VStack>
);

const formatRange = (f: JobDataField) => {
    if (f.type === 'number') {
        const fmt = (v?: number) => (v === undefined ? '' : Math.abs(v) >= 1e6 || (v !== 0 && Math.abs(v) < 1e-3) ? v.toExponential(3) : +v.toFixed(4));
        return `${fmt(f.min)} … ${fmt(f.max)}`;
    }
    if (f.values === null) return 'many values';
    if (f.values) return f.values.slice(0, 8).join(', ') + (f.values.length > 8 ? `, … (${f.values.length})` : '');
    return '';
};

/** ms between two reads of the data of a running job (the server syncs it at most that often), and how long after its end */
const REFRESH = 30_000;
const SETTLE = 100_000;

/**
 * The Overview tab of a job: the panels of its layout (the log view, charts: GET
 * /jobs/<jr>/overview/layout), or the "explore data" layout: the data files of its artifact folders
 * (output/, runs/, results/) plotted with a chart builder, whose charts can be added to the layout of the job.
 */
export const JobDataOverview: React.FC<{
    jrJobId: string;
    /** the job is running (or waiting): its data is followed */
    live?: boolean;
    /** where the layout bar goes (the job info bar of the job page, through a portal); not given: on
     * top of the panels; null: nowhere yet (the target is being mounted) */
    layoutBarTarget?: HTMLElement | null;
}> = ({ jrJobId, live: liveProp = false, layoutBarTarget }) => {
    const queryClient = useQueryClient();
    // a collection (experiment, group, project) is followed while one of its jobs is not over
    const [jobsLive, setJobsLive] = useState(false);
    const live = liveProp || jobsLive;
    // the last files come back with the syncs after the end of the job: followed a little longer
    const [settling, setSettling] = useState(false);
    const wasLive = useRef(live);
    useEffect(() => {
        const ended = wasLive.current && !live;
        wasLive.current = live;
        if (!ended) return undefined;
        setSettling(true);
        const timer = window.setTimeout(() => setSettling(false), SETTLE);
        return () => window.clearTimeout(timer);
    }, [live]);
    const { data, dataUpdatedAt, isLoading, error, refetch, isFetching } = useQuery<JobData, ApiError>({
        queryKey: ['bujang-job-data', jrJobId],
        queryFn: () => getJobData(jrJobId),
        staleTime: 30_000,
        refetchInterval: live || settling ? REFRESH : false,
        retry: false,
    });
    // the files changed (a sync): their rows and the layout again
    const version = useMemo(() => (data?.files || []).map((f) => `${f.path}:${f.mtime}:${f.size}`).join('|'), [data]);
    const known = useRef<string | null>(null);
    useEffect(() => {
        if (!data) return;
        if (known.current !== null && known.current !== version) {
            queryClient.invalidateQueries({ queryKey: ['bujang-job-data-rows', jrJobId] });
            queryClient.invalidateQueries({ queryKey: ['bujang-overview-layout', jrJobId] });
        }
        // the images, ... are not in `data`: asked again with it
        if (known.current !== null) queryClient.invalidateQueries({ queryKey: ['bujang-job-artifacts', jrJobId] });
        known.current = version;
    }, [data, dataUpdatedAt, version, jrJobId, queryClient]);

    useEffect(() => setJobsLive(!!data?.jobs?.some((j) => !j.settled)), [data]);
    const files = useMemo(() => (data?.files || []).filter((f) => !f.error), [data]);
    // a job of several processes, each with its files: the panels show one of them, the first by default
    const ranks = useMemo(() => fileRanks(files), [files]);
    const rankList = useMemo(
        () => [...new Set([...ranks.values()].filter((r): r is number => r !== null))].sort((a, b) => a - b),
        [ranks],
    );
    const [pickedRank, setPickedRank] = useState<number | 'all' | null>(null);
    const rank = rankList.length < 2
        ? 'all'
        : pickedRank === 'all' || (pickedRank !== null && rankList.includes(pickedRank)) ? pickedRank : rankList[0];
    const rankFiles = useMemo(
        // the files of no rank are always there
        () => (rank === 'all' ? files : files.filter((f) => (ranks.get(f.path) ?? rank) === rank)),
        [files, ranks, rank],
    );
    const [selectedFiles, setSelectedFiles] = useState<string[] | null>(null);
    const activeFiles = useMemo(
        () => files.filter((f) => selectedFiles === null || selectedFiles.includes(f.path)),
        [files, selectedFiles],
    );

    // events of the selected files, the plotted ones (role metric) first
    const events = useMemo(() => {
        const counts = new Map<string, number>();
        const order = new Map<string, number>();
        activeFiles.forEach((f) => f.events?.forEach((e) => {
            counts.set(e.event, (counts.get(e.event) || 0) + e.count);
            order.set(e.event, Math.min(order.get(e.event) ?? 9, ROLE_ORDER[e.role] ?? 0));
        }));
        return [...counts.entries()].sort(
            (a, b) => (order.get(a[0]) ?? 0) - (order.get(b[0]) ?? 0) || b[1] - a[1],
        );
    }, [activeFiles]);
    const [event, setEvent] = useState<string | null>(null);
    const activeEvent = event !== null && events.some(([e]) => e === event) ? event : events[0]?.[0] ?? '';

    // fields of the event, merged over the selected files
    const fields = useMemo(() => mergeFields(activeFiles, activeEvent), [activeFiles, activeEvent]);
    const fieldMap = useMemo(() => new Map([...fields, ...FILE_FIELDS].map((f) => [f.name, f])), [fields]);
    const fieldOptions = useMemo(() => [...fields, ...FILE_FIELDS], [fields]);

    // builder: guessed again when the event or the picked files change (not for the files a sync adds)
    const [builder, setBuilder] = useState<Builder>(EMPTY_BUILDER);
    const guessKey = `${activeEvent}|${selectedFiles === null ? '*' : selectedFiles.join(',')}`;
    const lastGuess = useRef<string>('');
    useEffect(() => {
        if (fields.length && lastGuess.current !== guessKey) {
            lastGuess.current = guessKey;
            setBuilder(guessBuilder(fields, filesWithEvent(activeFiles, activeEvent).length > 1));
        }
    }, [guessKey, fields, activeFiles, activeEvent]);

    const spec = useMemo(() => buildSpec(builder, fieldMap), [builder, fieldMap]);

    // rows: only the fields of the spec
    const rowsQuery = useMemo(() => {
        // the fields of the data (not the ones the spec computes: time_date)
        const wanted = [...specFields(spec)].filter((f) => !f.startsWith('_') && fieldMap.has(f));
        // only the rows with the x and y of the builder: the others (gpudata, ...) would fill the limit
        const required = [builder.x, builder.yAggregate === 'count' ? '' : builder.y]
            .filter((f) => f && !f.startsWith('_') && fieldMap.has(f));
        return {
            files: selectedFiles === null ? undefined : activeFiles.map((f) => f.path),
            events: activeEvent ? [activeEvent] : undefined,
            fields: wanted.length ? wanted : undefined,
            require: required.length ? required : undefined,
            limit: ROW_LIMIT,
        };
    }, [spec, builder, fieldMap, selectedFiles, activeFiles, activeEvent]);
    const { data: rows, isFetching: rowsLoading, error: rowsError } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-job-data-rows', jrJobId, rowsQuery],
        queryFn: () => getJobDataRows(jrJobId, rowsQuery),
        enabled: !!data && activeFiles.length > 0,
        staleTime: 30_000,
        refetchInterval: rowsRefetchInterval,
        placeholderData: (previous) => previous,
    });

    const setB = (patch: Partial<Builder>) => setBuilder((b) => ({ ...b, ...patch }));

    // the layout: the server's, or the one being edited (`draft`, until saved or discarded)
    const layoutKey = ['bujang-overview-layout', jrJobId];
    const { data: found, error: layoutError } = useQuery<JobOverviewLayout, ApiError>({
        queryKey: layoutKey,
        queryFn: () => getJobOverviewLayout(jrJobId),
        enabled: !!data,
        staleTime: 30_000,
        retry: false,
    });
    const [draft, setDraft] = useState<OverviewLayout | null>(null);
    const [editing, setEditing] = useState(false);
    const [view, setView] = useState<OverviewView>('job');
    // the layout picked in the list; the one of the job when none (or when it is gone)
    const [picked, setPicked] = useState<string | null>(null);
    const shown = found?.layouts.find((entry) => layoutKeyOf(entry.source) === picked) ?? found;
    // the layout while an editor is open: a refresh that changes it would close the editor
    const [frozen, setFrozen] = useState<OverviewLayout | null>(null);
    const layout = draft ?? frozen ?? shown?.layout ?? null;
    const changeView = (next: OverviewView, key?: string) => {
        if (key !== undefined && shown && key !== layoutKeyOf(shown.source)) {
            if (draft && !window.confirm('Discard the changes of this layout?')) return;
            setDraft(null);
            setEditing(false);
            setPicked(key);
        }
        setView(next);
    };
    const changeLayout = (next: OverviewLayout) => {
        setDraft(next);
        setEditing(true);
    };
    const saveLayout = useMutation<unknown, ApiError, { target: 'experiment' | 'script' | 'default' | 'collection'; layout: OverviewLayout | null }>({
        mutationFn: ({ target, layout: value }) => {
            if (target === 'default') return updateSettings({ overview_layout: value });
            if (target === 'collection') {
                if (!found?.keys.collection) throw new Error('not the Overview of a collection');
                return saveOverviewLayout(found.keys.collection.scope, found.keys.collection.key, value);
            }
            const key = target === 'experiment' ? found?.keys.experiment : found?.keys.script;
            return saveOverviewLayout(target, key || '', value);
        },
        onSuccess: (_, { target, layout: value }) => {
            setDraft(null);
            setEditing(false);
            setPicked(null);
            queryClient.invalidateQueries({ queryKey: ['bujang-overview-layout'] });
            const what = target === 'default'
                ? 'the default layout'
                : target === 'collection'
                    ? `${found?.keys.collection?.scope} ${found?.keys.collection?.key}`
                    : `the ${target} ${target === 'experiment' ? found?.keys.experiment : found?.keys.script}`;
            toaster.create({ title: value ? `Layout saved for ${what}` : `Layout of ${what} removed`, type: 'success', duration: 3000 });
        },
        onError: (err) => toaster.create({ title: 'Could not save the layout', description: err.message, type: 'error' }),
    });
    // where the explorer adds its chart: the end of the layout, or a column ("<panel>.<column>")
    const [target, setTarget] = useState('');
    const columnTargets = (layout?.panels || []).flatMap((p, i) => (
        p.kind === 'columns' ? p.columns.map((_, c) => ({ value: `${i}.${c}`, label: `row ${i + 1}, column ${c + 1}` })) : []
    ));
    const [skip, setSkip] = useState(0);
    const shownRows = useMemo(() => rows && skipFirst(rows, spec, skip), [rows, spec, skip]);
    const addToLayout = () => {
        const base = layout ?? { panels: [] };
        const chosen = selectedFiles === null ? {} : { files: activeFiles.map((f) => f.path).join(',') };
        const panel: OverviewBlock = { ...panelOfBuilder(builder, activeEvent), ...chosen, ...(skip ? { skip } : {}) };
        const [row, col] = columnTargets.some((t) => t.value === target) ? target.split('.').map(Number) : [-1, -1];
        changeLayout({
            panels: row < 0
                ? [...base.panels, panel]
                : base.panels.map((p, i) => (
                    i === row && p.kind === 'columns'
                        ? { ...p, columns: p.columns.map((blocks, c) => (c === col ? [...blocks, panel] : blocks)) }
                        : p
                )),
        });
        toaster.create({ title: 'Chart added to the job layout', description: 'Save the layout to keep it.', type: 'info', duration: 3000 });
    };

    if (isLoading) {
        return (
            <VStack py={10}><Spinner size="lg" /><Text>Reading the data files…</Text></VStack>
        );
    }
    if (error) {
        return (
            <Alert.Root status="error">
                <Alert.Indicator />
                <Alert.Content>
                    <Alert.Title>Could not list the data files</Alert.Title>
                    <Alert.Description>{error.message}</Alert.Description>
                </Alert.Content>
            </Alert.Root>
        );
    }
    const cardProps = { bg: 'var(--color-bg-card)', border: '1px solid', borderColor: 'var(--color-border)' } as const;
    const placeLayoutBar = (bar: React.ReactElement) => (
        layoutBarTarget === undefined ? bar : layoutBarTarget ? createPortal(bar, layoutBarTarget) : null
    );

    return (
        <CollectionJobs.Provider value={data?.jobs ?? null}>
        <VStack align="stretch" gap={4} pb={6}>
            {!files.length && (
                <Card.Root {...cardProps}>
                    <Card.Body p={3}>
                        <Text color="var(--color-text-muted)">
                            No data files (*.jsonl, *.ndjson, *.data, or a format of a plugin) in {(data?.folders || ['output']).map((f) => `${f}/`).join(', ')} of this job.
                            A job writes its results in <Code>output/</Code>.
                        </Text>
                        <Button mt={3} size="sm" variant="outline" onClick={() => refetch()} loading={isFetching} alignSelf="start">
                            <LuRefreshCw /> Check again
                        </Button>
                    </Card.Body>
                </Card.Root>
            )}

            {/* The layout and its panels (a job without data may have media) */}
            {layoutError && (
                <Alert.Root status="error">
                    <Alert.Indicator />
                    <Alert.Description>Could not read the layout: {layoutError.message}</Alert.Description>
                </Alert.Root>
            )}
            {found && shown && layout && (
                <>
                    {placeLayoutBar(<LayoutBar
                        bare={layoutBarTarget !== undefined}
                        found={found}
                        source={shown.source}
                        view={view}
                        onView={changeView}
                        dirty={draft !== null}
                        editing={editing}
                        saving={saveLayout.isPending}
                        onEdit={setEditing}
                        onSave={(target) => saveLayout.mutate({ target, layout })}
                        onDiscard={() => { setDraft(null); setEditing(false); }}
                        onReset={() => {
                            const { kind, name } = shown.source;
                            if ((kind === 'experiment' || kind === 'script') && window.confirm(`Remove the layout saved for the ${kind} ${name}?`)) {
                                saveLayout.mutate({ target: kind, layout: null });
                            } else if (found?.keys.collection && kind === found.keys.collection.scope
                                && window.confirm(`Remove the layout saved for ${kind} ${name}?`)) {
                                saveLayout.mutate({ target: 'collection', layout: null });
                            }
                        }}
                    />)}
                    {view === 'job' && rankList.length > 1 && (
                        <HStack gap={2} justify="flex-end">
                            <Text fontSize="xs" color="var(--color-text-muted)">Rank</Text>
                            <NativeSelect.Root size="xs" w="110px" title="The process whose data the panels show">
                                <NativeSelect.Field
                                    aria-label="Rank"
                                    value={String(rank)}
                                    onChange={(e) => setPickedRank(e.target.value === 'all' ? 'all' : Number(e.target.value))}
                                >
                                    {rankList.map((r) => <option key={r} value={r}>rank {r}</option>)}
                                    <option value="all">all ranks</option>
                                </NativeSelect.Field>
                                <NativeSelect.Indicator />
                            </NativeSelect.Root>
                        </HStack>
                    )}
                    {view === 'job' && (
                        <LayoutPanels jrJobId={jrJobId} files={rankFiles} oneRank={rank !== 'all'} layout={layout} available={found.blocks ?? []} editing={editing} onChange={setDraft} onEditor={(open) => setFrozen(open ? layout : null)} />
                    )}
                </>
            )}

            {/* The explorer, also when the layout cannot be read */}
            {files.length > 0 && (view === 'explore' || layoutError) && (<>
            {/* Files and event */}
            <Card.Root {...cardProps}>
                <Card.Body px={3} py={2}>
                    <Flex gap={6} wrap="wrap" align="start">
                        <VStack align="stretch" gap={1} flex="1" minW="300px">
                            <HStack justify="space-between">
                                <Text fontSize="sm" fontWeight="semibold">Files</Text>
                                <HStack gap={2}>
                                    <Button size="2xs" variant="ghost" onClick={() => setSelectedFiles(null)}>all</Button>
                                    <Button size="2xs" variant="ghost" onClick={() => setSelectedFiles([])}>none</Button>
                                    <Button size="2xs" variant="ghost" onClick={() => refetch()} loading={isFetching} title="Read the files again">
                                        <LuRefreshCw />
                                    </Button>
                                </HStack>
                            </HStack>
                            <Box maxH="140px" overflowY="auto">
                                {files.map((f) => {
                                    const checked = selectedFiles === null || selectedFiles.includes(f.path);
                                    return (
                                        <Checkbox.Root
                                            key={f.path}
                                            size="sm"
                                            checked={checked}
                                            display="flex"
                                            onCheckedChange={(e) => {
                                                const current = selectedFiles ?? files.map((x) => x.path);
                                                setSelectedFiles(e.checked ? [...current, f.path] : current.filter((p) => p !== f.path));
                                            }}
                                        >
                                            <Checkbox.HiddenInput />
                                            <Checkbox.Control />
                                            <Checkbox.Label fontFamily="mono" fontSize="xs">
                                                {f.path} <Text as="span" color="var(--color-text-muted)">· {f.rows} rows</Text>
                                            </Checkbox.Label>
                                        </Checkbox.Root>
                                    );
                                })}
                            </Box>
                        </VStack>
                        <VStack align="stretch" gap={1}>
                            <Text fontSize="sm" fontWeight="semibold">Event</Text>
                            <Wrap gap={1} maxW="360px">
                                {events.map(([name, count]) => (
                                    <Button
                                        key={name || '(none)'}
                                        size="xs"
                                        variant={name === activeEvent ? 'solid' : 'outline'}
                                        onClick={() => setEvent(name)}
                                    >
                                        {name || '(records)'} <Badge size="xs" variant="subtle">{count}</Badge>
                                    </Button>
                                ))}
                            </Wrap>
                        </VStack>
                    </Flex>
                </Card.Body>
            </Card.Root>

            {/* Chart builder + chart */}
            <Card.Root {...cardProps}>
                <Card.Body px={3} py={2}>
                    <Wrap gap={3} align="end" mb={3}>
                        <VStack align="stretch" gap={0}>
                            <Text fontSize="xs" color="var(--color-text-muted)">mark</Text>
                            <NativeSelect.Root size="sm" w="110px">
                                <NativeSelect.Field value={builder.mark} onChange={(e) => setB({ mark: e.target.value as Builder['mark'] })}>
                                    {MARKS.map((m) => <option key={m} value={m}>{m}</option>)}
                                </NativeSelect.Field>
                                <NativeSelect.Indicator />
                            </NativeSelect.Root>
                        </VStack>
                        <FieldSelect label="x" value={builder.x} onChange={(x) => setB({ x })} fields={fieldOptions} />
                        <FieldSelect label="y" value={builder.y} onChange={(y) => setB({ y })} fields={fieldOptions} />
                        <VStack align="stretch" gap={0}>
                            <Text fontSize="xs" color="var(--color-text-muted)">y aggregate</Text>
                            <NativeSelect.Root size="sm" w="100px">
                                <NativeSelect.Field value={builder.yAggregate} onChange={(e) => setB({ yAggregate: e.target.value as Builder['yAggregate'] })}>
                                    {AGGREGATES.map((a) => <option key={a} value={a}>{a || '—'}</option>)}
                                </NativeSelect.Field>
                                <NativeSelect.Indicator />
                            </NativeSelect.Root>
                        </VStack>
                        <FieldSelect label="color" value={builder.color} onChange={(color) => setB({ color })} fields={fieldOptions} />
                        <FieldSelect label="column" value={builder.column} onChange={(column) => setB({ column })} fields={fieldOptions} />
                        <FieldSelect label="row" value={builder.row} onChange={(row) => setB({ row })} fields={fieldOptions} />
                        <Checkbox.Root size="sm" checked={builder.logX} onCheckedChange={(e) => setB({ logX: !!e.checked })}>
                            <Checkbox.HiddenInput /><Checkbox.Control /><Checkbox.Label fontSize="xs">log x</Checkbox.Label>
                        </Checkbox.Root>
                        <Checkbox.Root size="sm" checked={builder.logY} onCheckedChange={(e) => setB({ logY: !!e.checked })}>
                            <Checkbox.HiddenInput /><Checkbox.Control /><Checkbox.Label fontSize="xs">log y</Checkbox.Label>
                        </Checkbox.Root>
                        <Checkbox.Root
                            size="sm"
                            checked={builder.zero || builder.mark === 'bar' || builder.mark === 'area'}
                            disabled={builder.mark === 'bar' || builder.mark === 'area'}
                            onCheckedChange={(e) => setB({ zero: !!e.checked })}
                        >
                            <Checkbox.HiddenInput /><Checkbox.Control /><Checkbox.Label fontSize="xs">include 0</Checkbox.Label>
                        </Checkbox.Root>
                    </Wrap>
                    <HStack gap={3} mb={2} fontSize="xs" color="var(--color-text-muted)">
                        {rowsLoading && <Spinner size="xs" />}
                        {rows && <Text>{rows.length}{rows.length >= ROW_LIMIT ? '+ (first rows only)' : ''} rows</Text>}
                        {columnTargets.length > 0 && (
                            <NativeSelect.Root size="xs" w="150px" ml="auto">
                                <NativeSelect.Field value={target} onChange={(e) => setTarget(e.target.value)} aria-label="Where to add the chart">
                                    <option value="">end of the layout</option>
                                    {columnTargets.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                                </NativeSelect.Field>
                                <NativeSelect.Indicator />
                            </NativeSelect.Root>
                        )}
                        <SkipInput value={skip} onChange={setSkip} />
                        <Button size="2xs" variant="outline" ml={columnTargets.length ? undefined : 'auto'} onClick={addToLayout} disabled={!layout}
                            title="Add this chart to the layout of the job (then save the layout)">
                            <LuPlus /> Add to job layout
                        </Button>
                    </HStack>
                    {rowsError && (
                        <Alert.Root status="error" mb={2}>
                            <Alert.Indicator />
                            <Alert.Description>{rowsError.message}</Alert.Description>
                        </Alert.Root>
                    )}
                    {shownRows && <VegaChart spec={spec} rows={shownRows} />}
                </Card.Body>
            </Card.Root>

            {/* Fields */}
            <Card.Root {...cardProps}>
                <Card.Header px={3} py={2}>
                    <Text fontSize="sm" fontWeight="semibold">
                        Fields of {activeEvent ? <Code>{activeEvent}</Code> : 'the records'} · click to plot on y (number) or x
                    </Text>
                </Card.Header>
                <Card.Body px={3} pt={0} pb={3} maxH="360px" overflowY="auto">
                    <Table.Root size="sm" variant="line">
                        <Table.Header>
                            <Table.Row>
                                <Table.ColumnHeader>field</Table.ColumnHeader>
                                <Table.ColumnHeader>type</Table.ColumnHeader>
                                <Table.ColumnHeader textAlign="end">count</Table.ColumnHeader>
                                <Table.ColumnHeader>range / values</Table.ColumnHeader>
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {fields.map((f) => (
                                <Table.Row
                                    key={f.name}
                                    cursor="pointer"
                                    _hover={{ bg: 'var(--color-bg-hover, rgba(127,127,127,0.08))' }}
                                    onClick={() => setB(f.type === 'number' ? { y: f.name } : { x: f.name })}
                                >
                                    <Table.Cell fontFamily="mono" fontSize="xs">{f.name}</Table.Cell>
                                    <Table.Cell fontSize="xs">{f.type}</Table.Cell>
                                    <Table.Cell fontSize="xs" textAlign="end">{f.count}</Table.Cell>
                                    <Table.Cell fontSize="xs" color="var(--color-text-muted)">{formatRange(f)}</Table.Cell>
                                </Table.Row>
                            ))}
                        </Table.Body>
                    </Table.Root>
                </Card.Body>
            </Card.Root>
            </>)}
        </VStack>
        </CollectionJobs.Provider>
    );
};
