import React, { useEffect, useMemo, useRef, useState } from 'react';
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
import { LuCopy, LuPlus, LuRefreshCw } from 'react-icons/lu';
import {
    getJobData,
    getJobDataRows,
    getJobOverviewLayout,
    jobDataRowsUrl,
    saveOverviewLayout,
    updateSettings,
} from '../api';
import type { ApiError, JobData, JobDataField, JobOverviewLayout, OverviewLayout, OverviewPanel } from '../types';
import { MonacoEditor } from '../components/MonacoEditor';
import { toaster } from '../toast';
import {
    AGGREGATES,
    type Builder,
    EMPTY_BUILDER,
    FILE_FIELDS,
    MARKS,
    ROLE_ORDER,
    ROW_LIMIT,
    VegaChart,
    buildSpec,
    filesWithEvent,
    guessBuilder,
    mergeFields,
    panelOfBuilder,
    specFields,
} from './dataCharts';
import { LayoutBar, LayoutPanels } from './OverviewPanels';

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

/**
 * The Overview tab of a job: the panels of its layout (the log view, charts: GET
 * /jobs/<jr>/overview/layout), then an explorer of the JSONL files of its artifact folders (output/,
 * runs/, results/) plotted with Vega-Lite. Its builder writes the spec; the spec can be edited by hand,
 * is shown with the rows URL as an Altair snippet, and can be added to the layout.
 */
export const JobDataOverview: React.FC<{ jrJobId: string }> = ({ jrJobId }) => {
    const { data, isLoading, error, refetch, isFetching } = useQuery<JobData, ApiError>({
        queryKey: ['bujang-job-data', jrJobId],
        queryFn: () => getJobData(jrJobId),
        staleTime: 30_000,
        retry: false,
    });

    const files = useMemo(() => (data?.files || []).filter((f) => !f.error), [data]);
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

    // builder: guessed again when the event or the files change, until edited
    const [builder, setBuilder] = useState<Builder>(EMPTY_BUILDER);
    const guessKey = `${activeEvent}|${activeFiles.map((f) => f.path).join(',')}`;
    const lastGuess = useRef<string>('');
    useEffect(() => {
        if (fields.length && lastGuess.current !== guessKey) {
            lastGuess.current = guessKey;
            setBuilder(guessBuilder(fields, filesWithEvent(activeFiles, activeEvent).length > 1));
        }
    }, [guessKey, fields, activeFiles, activeEvent]);

    // the spec: from the builder, or edited by hand
    const builtSpec = useMemo(() => buildSpec(builder, fieldMap), [builder, fieldMap]);
    const [specText, setSpecText] = useState<string | null>(null);
    const { spec, specError } = useMemo(() => {
        if (specText === null) return { spec: builtSpec, specError: null };
        try {
            return { spec: JSON.parse(specText) as Record<string, unknown>, specError: null };
        } catch (err) {
            return { spec: null, specError: err instanceof Error ? err.message : String(err) };
        }
    }, [specText, builtSpec]);
    // the chart keeps the last valid spec while the one typed does not parse
    const [lastSpec, setLastSpec] = useState<Record<string, unknown> | null>(null);
    useEffect(() => { if (spec) setLastSpec(spec); }, [spec]);

    // rows: only the fields of the builder's spec; a spec edited by hand gets whole rows (its
    // transforms may read any field)
    const rowsQuery = useMemo(() => {
        const byBuilder = specText === null;
        // the fields of the data (not the ones the spec computes: time_date)
        const wanted = byBuilder && lastSpec
            ? [...specFields(lastSpec)].filter((f) => !f.startsWith('_') && fieldMap.has(f))
            : [];
        // only the rows with the x and y of the builder: the others (gpudata, ...) would fill the limit
        const required = byBuilder
            ? [builder.x, builder.yAggregate === 'count' ? '' : builder.y].filter((f) => f && !f.startsWith('_') && fieldMap.has(f))
            : [];
        return {
            files: selectedFiles === null ? undefined : activeFiles.map((f) => f.path),
            events: activeEvent ? [activeEvent] : undefined,
            fields: wanted.length ? wanted : undefined,
            require: required.length ? required : undefined,
            limit: ROW_LIMIT,
        };
    }, [lastSpec, specText, builder, fieldMap, selectedFiles, activeFiles, activeEvent]);
    const { data: rows, isFetching: rowsLoading, error: rowsError } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-job-data-rows', jrJobId, rowsQuery],
        queryFn: () => getJobDataRows(jrJobId, rowsQuery),
        enabled: !!data && activeFiles.length > 0 && !!lastSpec,
        staleTime: 30_000,
        placeholderData: (previous) => previous,
    });

    const rowsUrl = useMemo(() => new URL(jobDataRowsUrl(jrJobId, rowsQuery), window.location.href).toString(), [jrJobId, rowsQuery]);
    const altair = useMemo(() => {
        if (!lastSpec) return '';
        const { datasets: _datasets, ...rest } = lastSpec as Record<string, unknown>;
        const forAltair = { ...rest, data: { url: rowsUrl, format: { type: 'json' } } };
        return `import altair as alt\n\nchart = alt.Chart.from_dict(${JSON.stringify(forAltair, null, 4)
            .replace(/\btrue\b/g, 'True').replace(/\bfalse\b/g, 'False').replace(/\bnull\b/g, 'None')})\nchart`;
    }, [lastSpec, rowsUrl]);

    const copy = (text: string, what: string) => {
        navigator.clipboard?.writeText(text).then(
            () => toaster.create({ title: `${what} copied`, type: 'success', duration: 2000 }),
            () => toaster.create({ title: `Could not copy ${what}`, type: 'error' }),
        );
    };

    const setB = (patch: Partial<Builder>) => {
        setSpecText(null);
        setBuilder((b) => ({ ...b, ...patch }));
    };

    // the layout: the server's, or the one being edited (`draft`, until saved or discarded)
    const queryClient = useQueryClient();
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
    const layout = draft ?? found?.layout ?? null;
    const changeLayout = (next: OverviewLayout) => {
        setDraft(next);
        setEditing(true);
    };
    const saveLayout = useMutation<unknown, ApiError, { target: 'experiment' | 'script' | 'default'; layout: OverviewLayout | null }>({
        mutationFn: ({ target, layout: value }) => {
            if (target === 'default') return updateSettings({ overview_layout: value });
            const key = target === 'experiment' ? found?.keys.experiment : found?.keys.script;
            return saveOverviewLayout(target, key || '', value);
        },
        onSuccess: (_, { target, layout: value }) => {
            setDraft(null);
            setEditing(false);
            queryClient.invalidateQueries({ queryKey: ['bujang-overview-layout'] });
            const what = target === 'default' ? 'the default layout' : `the ${target} ${target === 'experiment' ? found?.keys.experiment : found?.keys.script}`;
            toaster.create({ title: value ? `Layout saved for ${what}` : `Layout of ${what} removed`, type: 'success', duration: 3000 });
        },
        onError: (err) => toaster.create({ title: 'Could not save the layout', description: err.message, type: 'error' }),
    });
    const addToLayout = () => {
        const base = layout ?? { panels: [] };
        const chosen = selectedFiles === null ? {} : { files: activeFiles.map((f) => f.path).join(',') };
        const panel: OverviewPanel = specText !== null && lastSpec
            ? { kind: 'chart', title: activeEvent || 'records', event: activeEvent, spec: lastSpec, ...chosen }
            : { ...panelOfBuilder(builder, activeEvent), ...chosen };
        changeLayout({ panels: [...base.panels, panel] });
        toaster.create({ title: 'Chart added to the layout', description: 'Save the layout to keep it.', type: 'info', duration: 3000 });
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
    if (!files.length) {
        return (
            <Card.Root bg="var(--color-bg-card)" border="1px solid" borderColor="var(--color-border)">
                <Card.Body p={3}>
                    <Text color="var(--color-text-muted)">
                        No JSONL data (*.jsonl, *.ndjson, *.data) in {(data?.folders || ['output']).map((f) => `${f}/`).join(', ')} of this job.
                        A job writes its results in <Code>output/</Code>.
                    </Text>
                    <Button mt={3} size="sm" variant="outline" onClick={() => refetch()} loading={isFetching} alignSelf="start">
                        <LuRefreshCw /> Check again
                    </Button>
                </Card.Body>
            </Card.Root>
        );
    }

    const cardProps = { bg: 'var(--color-bg-card)', border: '1px solid', borderColor: 'var(--color-border)' } as const;

    return (
        <VStack align="stretch" gap={4} pb={6}>
            {/* The layout and its panels */}
            {layoutError && (
                <Alert.Root status="error">
                    <Alert.Indicator />
                    <Alert.Description>Could not read the layout: {layoutError.message}</Alert.Description>
                </Alert.Root>
            )}
            {found && layout && (
                <>
                    <LayoutBar
                        found={found}
                        dirty={draft !== null}
                        editing={editing}
                        saving={saveLayout.isPending}
                        onEdit={setEditing}
                        onSave={(target) => saveLayout.mutate({ target, layout })}
                        onDiscard={() => { setDraft(null); setEditing(false); }}
                        onReset={() => {
                            const { kind, name } = found.source;
                            if ((kind === 'experiment' || kind === 'script') && window.confirm(`Remove the layout saved for the ${kind} ${name}?`)) {
                                saveLayout.mutate({ target: kind, layout: null });
                            }
                        }}
                    />
                    <LayoutPanels jrJobId={jrJobId} files={files} layout={layout} editing={editing} onChange={changeLayout} />
                </>
            )}

            <Text fontSize="sm" fontWeight="semibold" pt={2}>Explore the data</Text>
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
                                        onClick={() => { setEvent(name); setSpecText(null); }}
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
                        {specText !== null && <Badge size="xs" colorPalette="orange">spec edited by hand</Badge>}
                        <Button size="2xs" variant="outline" ml="auto" onClick={addToLayout} disabled={!lastSpec}
                            title="Add this chart to the layout above (then save the layout)">
                            <LuPlus /> Add to layout
                        </Button>
                    </HStack>
                    {rowsError && (
                        <Alert.Root status="error" mb={2}>
                            <Alert.Indicator />
                            <Alert.Description>{rowsError.message}</Alert.Description>
                        </Alert.Root>
                    )}
                    {lastSpec && rows && <VegaChart spec={lastSpec} rows={rows} />}
                </Card.Body>
            </Card.Root>

            {/* Spec + Altair */}
            <Flex gap={4} direction={{ base: 'column', xl: 'row' }}>
                <Card.Root {...cardProps} flex="1" minW={0}>
                    <Card.Header px={3} py={2}>
                        <HStack justify="space-between">
                            <Text fontSize="sm" fontWeight="semibold">Vega-Lite spec (data: the dataset "rows")</Text>
                            <HStack gap={1}>
                                {specText !== null && (
                                    <Button size="xs" variant="ghost" onClick={() => setSpecText(null)}>
                                        back to the builder
                                    </Button>
                                )}
                                <Button size="xs" variant="ghost" onClick={() => copy(specText ?? JSON.stringify(builtSpec, null, 2), 'Spec')}>
                                    <LuCopy />
                                </Button>
                            </HStack>
                        </HStack>
                        {specError && <Text fontSize="xs" color="red.500">{specError}</Text>}
                    </Card.Header>
                    <Card.Body px={3} pt={0} pb={3}>
                        <MonacoEditor
                            value={specText ?? JSON.stringify(builtSpec, null, 2)}
                            onChange={(value) => setSpecText(value)}
                            language="json"
                            height="320px"
                        />
                    </Card.Body>
                </Card.Root>
                <Card.Root {...cardProps} flex="1" minW={0}>
                    <Card.Header px={3} py={2}>
                        <HStack justify="space-between">
                            <Text fontSize="sm" fontWeight="semibold">Altair</Text>
                            <HStack gap={1}>
                                <Button size="xs" variant="ghost" onClick={() => copy(rowsUrl, 'Rows URL')}>rows URL</Button>
                                <Button size="xs" variant="ghost" onClick={() => copy(altair, 'Altair code')}><LuCopy /></Button>
                            </HStack>
                        </HStack>
                    </Card.Header>
                    <Card.Body px={3} pt={0} pb={3}>
                        <Box as="pre" fontFamily="mono" fontSize="xs" overflow="auto" maxH="320px" p={2}
                            bg="var(--color-bg)" border="1px solid" borderColor="var(--color-border)" borderRadius="md">
                            {altair}
                        </Box>
                    </Card.Body>
                </Card.Root>
            </Flex>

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
        </VStack>
    );
};
