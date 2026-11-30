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
import { useQuery } from '@tanstack/react-query';
import { LuCopy, LuRefreshCw } from 'react-icons/lu';
import { getJobData, getJobDataRows, jobDataRowsUrl } from '../api';
import type { ApiError, JobData, JobDataField } from '../types';
import { MonacoEditor } from '../components/MonacoEditor';
import { useColorMode } from '../hooks/useColorMode';
import { toaster } from '../toast';

/** Rows fetched for a chart (the server caps at 500k) */
const ROW_LIMIT = 50_000;
/** Fields every row has: the file it comes from */
const FILE_FIELDS: JobDataField[] = [
    { name: '_name', type: 'string', count: 0 },
    { name: '_file', type: 'string', count: 0 },
];
const MARKS = ['point', 'line', 'bar', 'tick', 'boxplot', 'area', 'rect'] as const;
const AGGREGATES = ['', 'mean', 'median', 'sum', 'min', 'max', 'count'] as const;
/** The envelope events that are not data (the command, its output lines) */
const NOISE_EVENTS = new Set(['line', 'config', 'meta', 'start', 'end', 'stop', 'error']);

interface Builder {
    mark: (typeof MARKS)[number];
    x: string;
    y: string;
    yAggregate: (typeof AGGREGATES)[number];
    color: string;
    column: string;
    row: string;
    logX: boolean;
    logY: boolean;
    /** the number scales start at 0 (always for bar / area, whose length means something) */
    zero: boolean;
}

const EMPTY_BUILDER: Builder = {
    mark: 'point', x: '', y: '', yAggregate: '', color: '', column: '', row: '', logX: false, logY: false, zero: false,
};

const vlType = (field?: JobDataField) => (field?.type === 'number' ? 'quantitative' : 'nominal');

/** A number field holding unix seconds (time, timestamp): shown as dates */
const isUnixSeconds = (field?: JobDataField) =>
    !!field && field.type === 'number' && /time|stamp|date/i.test(field.name) &&
    (field.min ?? 0) > 1e9 && (field.max ?? 0) < 1e11;

/** datum["a"]["b"] of a dotted field, for a Vega expression */
const datumOf = (name: string) => `datum${name.split('.').map((p) => `[${JSON.stringify(p)}]`).join('')}`;

/** Vega-Lite spec of the builder; the rows are the named dataset "rows" */
const buildSpec = (b: Builder, fields: Map<string, JobDataField>): Record<string, unknown> => {
    const encoding: Record<string, unknown> = {};
    const transform: Record<string, unknown>[] = [];
    const keepsZero = b.zero || b.mark === 'bar' || b.mark === 'area';
    const channel = (name: string, extra: Record<string, unknown> = {}) => {
        const field = fields.get(name);
        if (isUnixSeconds(field)) {
            // seconds -> a date (Vega times are milliseconds)
            const as = `${name.replace(/\./g, '_')}_date`;
            if (!transform.some((t) => t.as === as)) transform.push({ calculate: `${datumOf(name)} * 1000`, as });
            return { field: as, type: 'temporal', title: name, ...extra };
        }
        const type = vlType(field);
        const scale = { ...(type === 'quantitative' && !keepsZero ? { zero: false } : {}), ...((extra.scale as object) || {}) };
        return { field: name, type, ...extra, ...(Object.keys(scale).length ? { scale } : {}) };
    };
    if (b.x) encoding.x = channel(b.x, b.logX ? { scale: { type: 'log' } } : {});
    if (b.y || b.yAggregate === 'count') {
        encoding.y = b.yAggregate === 'count'
            ? { aggregate: 'count', type: 'quantitative' }
            : channel(b.y, {
                ...(b.yAggregate ? { aggregate: b.yAggregate } : {}),
                ...(b.logY ? { scale: { type: 'log' } } : {}),
            });
    }
    if (b.color) encoding.color = channel(b.color, { legend: { labelLimit: 400 } });
    if (b.column) encoding.column = channel(b.column);
    if (b.row) encoding.row = channel(b.row);
    encoding.tooltip = [b.x, b.y, b.color, b.column, b.row, '_name']
        .filter((f, i, all) => f && all.indexOf(f) === i)
        .map((f) => ({ field: f, type: vlType(fields.get(f)) }));
    return {
        $schema: 'https://vega.github.io/schema/vega-lite/v5.json',
        data: { name: 'rows' },
        ...(transform.length ? { transform } : {}),
        // a composite mark (boxplot) takes no `tooltip` (Altair validates the spec)
        mark: { type: b.mark, ...(b.mark === 'boxplot' ? {} : { tooltip: true }), ...(b.mark === 'line' ? { point: true } : {}) },
        encoding,
        width: b.column ? 260 : 'container',
        height: 320,
        // the legend and the axes inside the container width, not past it
        ...(b.column ? {} : { autosize: { type: 'fit-x', contains: 'padding' } }),
    };
};

/** Defaults for a set of fields: a category on x, a rate-like number on y, the file as color */
const guessBuilder = (fields: JobDataField[], multipleFiles: boolean): Builder => {
    const numbers = fields.filter((f) => f.type === 'number' && f.name !== 'time');
    // the categories with the most values first (test names before task: detail / train)
    const categories = fields
        .filter((f) => f.type === 'string' && f.name !== 'event' && f.values && f.values.length > 1 && f.values.length <= 40)
        .sort((a, b) => (b.values?.length || 0) - (a.values?.length || 0));
    const y = numbers.find((f) => /rate|throughput|loss|value/i.test(f.name)) || numbers[0];
    const x = categories[0] || fields.find((f) => f.name === 'time') || numbers.find((f) => f !== y);
    return {
        ...EMPTY_BUILDER,
        mark: x?.type === 'string' ? 'boxplot' : 'point',
        x: x?.name || '',
        y: y?.name || '',
        color: multipleFiles ? '_name' : categories[1]?.name || '',
    };
};

/** The fields a spec reads (to fetch only those): every `field` of it */
const specFields = (spec: unknown, out = new Set<string>()): Set<string> => {
    if (Array.isArray(spec)) spec.forEach((item) => specFields(item, out));
    else if (spec && typeof spec === 'object') {
        for (const [key, value] of Object.entries(spec)) {
            if (key === 'field' && typeof value === 'string') out.add(value);
            else specFields(value, out);
        }
    }
    return out;
};

const isDarkPage = () =>
    typeof document !== 'undefined' &&
    (document.documentElement.classList.contains('dark') || document.documentElement.dataset.theme === 'dark');

/** A Vega-Lite spec rendered with vega-embed (loaded on first use), `rows` as the dataset "rows" */
const VegaChart: React.FC<{ spec: Record<string, unknown>; rows: Record<string, unknown>[] }> = ({ spec, rows }) => {
    const ref = useRef<HTMLDivElement>(null);
    const [error, setError] = useState<string | null>(null);
    const { colorMode } = useColorMode();

    useEffect(() => {
        let cancelled = false;
        let finalize: (() => void) | undefined;
        setError(null);
        import('vega-embed')
            .then(async ({ default: embed }) => {
                if (cancelled || !ref.current) return;
                const full = {
                    ...spec,
                    datasets: { ...((spec.datasets as object) || {}), rows },
                    background: 'transparent',
                };
                const result = await embed(ref.current, full as never, {
                    actions: { export: true, source: false, compiled: false, editor: false },
                    theme: colorMode === 'dark' || isDarkPage() ? 'dark' : undefined,
                    // canvas: the CSS reset of the page (font: inherit) would restyle the SVG texts Vega measured
                    renderer: 'canvas',
                });
                if (cancelled) result.finalize();
                else finalize = result.finalize;
            })
            .catch((err: unknown) => !cancelled && setError(err instanceof Error ? err.message : String(err)));
        return () => {
            cancelled = true;
            finalize?.();
        };
    }, [spec, rows, colorMode]);

    return (
        <Box w="100%" minH="340px">
            {error && (
                <Alert.Root status="error" mb={2}>
                    <Alert.Indicator />
                    <Alert.Content>
                        <Alert.Title>Chart error</Alert.Title>
                        <Alert.Description fontFamily="mono" fontSize="xs">{error}</Alert.Description>
                    </Alert.Content>
                </Alert.Root>
            )}
            <Box ref={ref} w="100%" />
        </Box>
    );
};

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
 * The Overview tab of a job: the JSONL files of its artifact folders (output/, runs/, results/)
 * plotted with Vega-Lite. A builder writes the spec; the spec can be edited by hand, and is shown
 * with the rows URL as an Altair snippet.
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

    // events of the selected files, data events first
    const events = useMemo(() => {
        const counts = new Map<string, number>();
        activeFiles.forEach((f) => f.events?.forEach((e) => counts.set(e.event, (counts.get(e.event) || 0) + e.count)));
        return [...counts.entries()].sort(
            (a, b) => Number(NOISE_EVENTS.has(a[0])) - Number(NOISE_EVENTS.has(b[0])) || b[1] - a[1],
        );
    }, [activeFiles]);
    const [event, setEvent] = useState<string | null>(null);
    const activeEvent = event !== null && events.some(([e]) => e === event) ? event : events[0]?.[0] ?? '';

    // fields of the event, merged over the selected files
    const fields = useMemo(() => {
        const merged = new Map<string, JobDataField>();
        activeFiles.forEach((f) =>
            f.events?.filter((e) => e.event === activeEvent).forEach((e) =>
                e.fields.forEach((field) => {
                    const prev = merged.get(field.name);
                    if (!prev) {
                        merged.set(field.name, { ...field, values: field.values ? [...field.values] : field.values });
                        return;
                    }
                    prev.count += field.count;
                    if (prev.type !== field.type) prev.type = 'mixed';
                    if (field.min !== undefined) prev.min = Math.min(prev.min ?? field.min, field.min);
                    if (field.max !== undefined) prev.max = Math.max(prev.max ?? field.max, field.max);
                    if (prev.values && field.values) prev.values = [...new Set([...prev.values, ...field.values])].sort();
                    else if (field.values === null) prev.values = null;
                }),
            ),
        );
        return [...merged.values()];
    }, [activeFiles, activeEvent]);
    const fieldMap = useMemo(() => new Map([...fields, ...FILE_FIELDS].map((f) => [f.name, f])), [fields]);
    const fieldOptions = useMemo(() => [...fields, ...FILE_FIELDS], [fields]);

    // builder: guessed again when the event or the files change, until edited
    const [builder, setBuilder] = useState<Builder>(EMPTY_BUILDER);
    const guessKey = `${activeEvent}|${activeFiles.map((f) => f.path).join(',')}`;
    const lastGuess = useRef<string>('');
    useEffect(() => {
        if (fields.length && lastGuess.current !== guessKey) {
            lastGuess.current = guessKey;
            setBuilder(guessBuilder(fields, activeFiles.length > 1));
        }
    }, [guessKey, fields, activeFiles.length]);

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
                <Card.Body>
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
            {/* Files and event */}
            <Card.Root {...cardProps}>
                <Card.Body py={3}>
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
                <Card.Body py={3}>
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
                    <Card.Header py={2}>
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
                    <Card.Body pt={0}>
                        <MonacoEditor
                            value={specText ?? JSON.stringify(builtSpec, null, 2)}
                            onChange={(value) => setSpecText(value)}
                            language="json"
                            height="320px"
                        />
                    </Card.Body>
                </Card.Root>
                <Card.Root {...cardProps} flex="1" minW={0}>
                    <Card.Header py={2}>
                        <HStack justify="space-between">
                            <Text fontSize="sm" fontWeight="semibold">Altair</Text>
                            <HStack gap={1}>
                                <Button size="xs" variant="ghost" onClick={() => copy(rowsUrl, 'Rows URL')}>rows URL</Button>
                                <Button size="xs" variant="ghost" onClick={() => copy(altair, 'Altair code')}><LuCopy /></Button>
                            </HStack>
                        </HStack>
                    </Card.Header>
                    <Card.Body pt={0}>
                        <Box as="pre" fontFamily="mono" fontSize="xs" overflow="auto" maxH="320px" p={2}
                            bg="var(--color-bg)" border="1px solid" borderColor="var(--color-border)" borderRadius="md">
                            {altair}
                        </Box>
                    </Card.Body>
                </Card.Root>
            </Flex>

            {/* Fields */}
            <Card.Root {...cardProps}>
                <Card.Header py={2}>
                    <Text fontSize="sm" fontWeight="semibold">
                        Fields of {activeEvent ? <Code>{activeEvent}</Code> : 'the records'} · click to plot on y (number) or x
                    </Text>
                </Card.Header>
                <Card.Body pt={0} maxH="360px" overflowY="auto">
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
