/** Charts of the JSONL data of a job: the chart builder, its Vega-Lite spec, and the chart itself. */
import React, { useEffect, useRef, useState } from 'react';
import { Alert, Box, HStack, Input, Text } from '@chakra-ui/react';
import type { JobData, JobDataField, JobDataRole, OverviewBlock } from '../types';
import { useColorMode } from '../hooks/useColorMode';

/** Rows fetched for a chart (the server caps at 500k) */
export const ROW_LIMIT = 50_000;
/** Fields every row has: the file it comes from */
export const FILE_FIELDS: JobDataField[] = [
    { name: '_name', type: 'string', count: 0 },
    { name: '_file', type: 'string', count: 0 },
];
export const MARKS = ['point', 'line', 'bar', 'tick', 'boxplot', 'area', 'rect'] as const;
export const AGGREGATES = ['', 'mean', 'median', 'sum', 'min', 'max', 'count'] as const;
/** Events listed first: the plotted ones (the server gives each event its role) */
export const ROLE_ORDER: Record<JobDataRole, number> = { metric: 0, other: 1, log: 2 };
/** The keys of a `bujang.instrumentation` line around its data: never a category of a chart */
export const ENVELOPE_FIELDS = new Set(['type', 'event', 'level', 'logger', 'message', 'exception']);

export interface Builder {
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

export const EMPTY_BUILDER: Builder = {
    mark: 'point', x: '', y: '', yAggregate: '', color: '', column: '', row: '', logX: false, logY: false, zero: false,
};

export const vlType = (field?: JobDataField) => (field?.type === 'number' ? 'quantitative' : 'nominal');

/** A number field holding unix seconds (time, timestamp): shown as dates */
export const isUnixSeconds = (field?: JobDataField) =>
    !!field && field.type === 'number' && /time|stamp|date/i.test(field.name) &&
    (field.min ?? 0) > 1e9 && (field.max ?? 0) < 1e11;

/** datum["a"]["b"] of a dotted field, for a Vega expression */
export const datumOf = (name: string) => `datum${name.split('.').map((p) => `[${JSON.stringify(p)}]`).join('')}`;

/** Vega-Lite spec of the builder; the rows are the named dataset "rows" */
export const buildSpec = (b: Builder, fields: Map<string, JobDataField>): Record<string, unknown> => {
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

/** Counters: on x, never on y (the finest first) */
const COUNTERS = ['step', 'global_step', 'iteration', 'iter', 'batch', 'epoch'];
const isCounter = (f: JobDataField) => COUNTERS.includes(f.name.toLowerCase()) || /^(rank|seed|pid|gpu|device)$/i.test(f.name);

/** Defaults for a set of fields: a category (else a step / epoch, else time) on x, a measure on y, the file as color */
export const guessBuilder = (fields: JobDataField[], multipleFiles: boolean): Builder => {
    const numbers = fields.filter((f) => f.type === 'number' && f.name !== 'time');
    // the categories with the most values first (test names before task: detail / train)
    const categories = fields
        .filter((f) => f.type === 'string' && !ENVELOPE_FIELDS.has(f.name) && f.values && f.values.length > 1 && f.values.length <= 40)
        .sort((a, b) => (b.values?.length || 0) - (a.values?.length || 0));
    const measures = numbers.filter((f) => !isCounter(f));
    const y =
        measures.find((f) => /rate|throughput|loss|acc|value|per_s|score|error/i.test(f.name)) ||
        measures[0] ||
        numbers[0];
    const counter = COUNTERS.map((name) => numbers.find((f) => f !== y && f.name.toLowerCase() === name)).find(Boolean);
    const x =
        categories[0] ||
        counter ||
        fields.find((f) => f.name === 'time') ||
        numbers.find((f) => f !== y);
    return {
        ...EMPTY_BUILDER,
        // a category: its distribution; a series over steps or time: a line
        mark: x?.type === 'string' ? 'boxplot' : x === counter || x?.name === 'time' ? 'line' : 'point',
        x: x?.name || '',
        y: y?.name || '',
        color: multipleFiles ? '_name' : categories[1]?.name || '',
    };
};

/** The fields a spec reads (to fetch only those): every `field` of it */
export const specFields = (spec: unknown, out = new Set<string>()): Set<string> => {
    if (Array.isArray(spec)) spec.forEach((item) => specFields(item, out));
    else if (spec && typeof spec === 'object') {
        for (const [key, value] of Object.entries(spec)) {
            if (key === 'field' && typeof value === 'string') out.add(value);
            else specFields(value, out);
        }
    }
    return out;
};

export const isDarkPage = () =>
    typeof document !== 'undefined' &&
    (document.documentElement.classList.contains('dark') || document.documentElement.dataset.theme === 'dark');

type Param = { name?: string; value?: unknown; select?: unknown; bind?: { input?: string; options?: unknown; labels?: string[] } };

/** The params of a spec with an input. The options of a select can be those of a field of the rows
 * (`options: {field: "epoch"}`), after "all" (null) */
export const boundParams = (spec: Record<string, unknown>, rows: Record<string, unknown>[], values: Map<string, unknown>): Param[] | undefined => {
    if (!Array.isArray(spec.params)) return undefined;
    return (spec.params as Param[]).map((param) => {
        if (!param.name || !param.bind || typeof param.bind !== 'object' || !param.bind.input) return param;
        let { bind } = param;
        const field = (bind.options as { field?: string } | undefined)?.field;
        let value = values.has(param.name) ? values.get(param.name) : param.value;
        if (typeof field === 'string') {
            const found = [...new Set(rows.map((r) => r[field]).filter((v) => v !== undefined && v !== null))] as (number | string)[];
            found.sort((a, b) => (typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b))));
            bind = { ...bind, options: [null, ...found], labels: ['all', ...found.map(String)] };
            if (!found.includes(value as number | string)) value = null;
        }
        return { ...param, bind, value };
    });
};

/** The fields of the x encodings of a spec, those of its layers included */
const xFields = (spec: unknown, out = new Set<string>()): Set<string> => {
    if (Array.isArray(spec)) spec.forEach((item) => xFields(item, out));
    else if (spec && typeof spec === 'object') {
        const x = (spec as { encoding?: { x?: { field?: unknown } } }).encoding?.x?.field;
        if (typeof x === 'string') out.add(x);
        for (const key of ['layer', 'hconcat', 'vconcat', 'concat', 'spec']) xFields((spec as Record<string, unknown>)[key], out);
    }
    return out;
};

/** The rows without the first `skip` x values of each event of each file. An x the spec computes: their `start`, else their `time` */
export const skipFirst = <T extends Record<string, unknown>, >(rows: T[], spec: unknown, skip: number): T[] => {
    if (!(skip > 0)) return rows;
    const fields = [...xFields(spec), 'start', 'time'];
    const groups = new Map<string, T[]>();
    rows.forEach((r) => {
        const key = `${r._file ?? ''}|${r.type ?? ''}`;
        const group = groups.get(key);
        if (group) group.push(r); else groups.set(key, [r]);
    });
    const dropped = new Set<T>();
    groups.forEach((group) => {
        const field = fields.find((f) => group.some((r) => typeof r[f] === 'number'));
        if (!field) return;
        const values = [...new Set(group.map((r) => r[field]).filter((v): v is number => typeof v === 'number'))].sort((a, b) => a - b);
        const last = values[Math.min(skip, values.length) - 1];
        group.forEach((r) => { if (typeof r[field] === 'number' && (r[field] as number) <= last) dropped.add(r); });
    });
    return rows.filter((r) => !dropped.has(r));
};

/** The number of first x values a chart leaves out */
export const SkipInput: React.FC<{ value: number; onChange: (skip: number) => void; onDone?: () => void }> = ({ value, onChange, onDone }) => (
    <HStack gap={1} as="label" title="Leave out the first x values (of each event of each file)">
        <Text fontSize="xs" color="var(--color-text-muted)">skip</Text>
        <Input
            size="2xs"
            w="56px"
            type="number"
            min={0}
            step={1}
            aria-label="First x values left out"
            value={value || ''}
            placeholder="0"
            onChange={(e) => onChange(Math.max(0, Math.floor(Number(e.target.value) || 0)))}
            onBlur={onDone}
            onKeyDown={(e) => { if (e.key === 'Enter') onDone?.(); }}
        />
    </HStack>
);

/** The signals holding the zoom of a spec: those of its interval params bound to the scales (`<param>_<field>`), null: no zoom */
export const zoomSignals = (spec: Record<string, unknown>): string[] => {
    const encoding = (spec.encoding ?? {}) as Record<string, { field?: string } | undefined>;
    return (Array.isArray(spec.params) ? (spec.params as { name?: string; bind?: unknown; select?: { encodings?: string[] } }[]) : [])
        .filter((p) => p.name && p.bind === 'scales')
        .flatMap((p) => (p.select?.encodings ?? ['x', 'y']).flatMap((channel) => {
            const field = encoding[channel]?.field;
            return field ? [`${p.name}_${field.replace(/\W/g, '_')}`] : [];
        }));
};

/** A Vega-Lite spec rendered with vega-embed (loaded on first use), `rows` as the dataset "rows" */
export const VegaChart: React.FC<{
    spec: Record<string, unknown>;
    rows: Record<string, unknown>[];
    /** where the inputs of the params go, under the chart when absent */
    controls?: HTMLElement | null;
}> = ({ spec, rows, controls }) => {
    const ref = useRef<HTMLDivElement>(null);
    const [error, setError] = useState<string | null>(null);
    const { colorMode } = useColorMode();
    // what is picked in the inputs of the chart, kept when its rows change
    const picked = useRef(new Map<string, unknown>());

    useEffect(() => {
        let cancelled = false;
        let finalize: (() => void) | undefined;
        setError(null);
        // one per chart made: an embed that ends too late fills one that is gone
        const inputs = controls ? document.createElement('div') : undefined;
        if (inputs) controls?.replaceChildren(inputs);
        import('vega-embed')
            .then(async ({ default: embed }) => {
                if (cancelled || !ref.current) return;
                const params = boundParams(spec, rows, picked.current);
                const full = {
                    ...spec,
                    ...(params ? { params } : {}),
                    datasets: { ...((spec.datasets as object) || {}), rows },
                    background: 'transparent',
                };
                const result = await embed(ref.current, full as never, {
                    actions: { export: true, source: false, compiled: false, editor: false },
                    theme: colorMode === 'dark' || isDarkPage() ? 'dark' : undefined,
                    // canvas: the CSS reset of the page (font: inherit) would restyle the SVG texts Vega measured
                    renderer: 'canvas',
                    ...(inputs ? { bind: inputs } : {}),
                });
                if (cancelled) {
                    result.finalize();
                    return;
                }
                finalize = result.finalize;
                params?.forEach(({ name, bind }) => {
                    if (name && bind && typeof bind === 'object' && bind.input) {
                        result.view.addSignalListener(name, (_, value) => {
                            picked.current.set(name, value);
                            // other rows: the zoom on the previous ones would hide them (once the update is over)
                            const zoomed = zoomSignals(spec);
                            if (!zoomed.length) return;
                            window.setTimeout(() => {
                                if (cancelled) return;
                                zoomed.forEach((signal) => {
                                    try { result.view.signal(signal, null); } catch { /* not a signal of this chart */ }
                                });
                                void result.view.runAsync();
                            });
                        });
                    }
                });
            })
            .catch((err: unknown) => !cancelled && setError(err instanceof Error ? err.message : String(err)));
        return () => {
            cancelled = true;
            finalize?.();
        };
    }, [spec, rows, colorMode, controls]);

    return (
        // room for the chart while it loads
        <Box w="100%" minH={`${Math.min(typeof spec.height === 'number' ? spec.height + 20 : spec.height ? 100 : 340, 340)}px`}>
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

/** The events of a panel (`event`: comma separated, "" for the records without event) */
export const panelEvents = (event?: string): string[] => {
    const list = (event || '').split(',').map((e) => e.trim()).filter(Boolean);
    return list.length ? list : [''];
};

/** The files that have rows of `event` (comma separated events) */
export const filesWithEvent = (files: JobData['files'], event: string): JobData['files'] => {
    const events = panelEvents(event);
    return files.filter((f) => f.events?.some((e) => events.includes(e.event)));
};

/** The rank of the process that wrote a file: its `rank` field, when all its rows have the same one */
const rankField = (file: JobData['files'][number]): number | null => {
    for (const e of file.events || []) {
        const field = e.fields.find((f) => f.name === 'rank' && f.type === 'number');
        if (field && field.min !== undefined) return field.min === field.max ? field.min : null;
    }
    return null;
};

/** The rank of each file (null: of none). In a job whose files have a `rank`, the others are told by their name, <name>.<rank>.jsonl */
export const fileRanks = (files: JobData['files']): Map<string, number | null> => {
    const ranks = new Map(files.map((f) => [f.path, rankField(f)]));
    const known = new Set([...ranks.values()].filter((r) => r !== null));
    files.forEach((f) => {
        const named = /\.(\d+)\.jsonl$/.exec(f.path);
        if (ranks.get(f.path) === null && named && known.has(Number(named[1])) && !f.events?.some((e) => e.fields.some((x) => x.name === 'rank'))) {
            ranks.set(f.path, Number(named[1]));
        }
    });
    return ranks;
};

/** The fields of `event` (comma separated events) in `files`, merged (counts added, ranges widened, values joined) */
export const mergeFields = (files: JobData['files'], event: string): JobDataField[] => {
    const merged = new Map<string, JobDataField>();
    const events = panelEvents(event);
    files.forEach((f) =>
        f.events?.filter((e) => events.includes(e.event)).forEach((e) =>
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
};

/** The files a panel reads (`files`: comma separated paths or globs, all when empty) */
export const panelFiles = <T extends { path: string }, >(files: T[], patterns?: string): T[] => {
    const wanted = (patterns || '').split(',').map((p) => p.trim()).filter(Boolean);
    if (!wanted.length) return files;
    const glob = (p: string) => new RegExp(`^${p.replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*/g, '[^/]*').replace(/\?/g, '.')}$`);
    return files.filter((f) => wanted.some((p) => f.path === p || glob(p).test(f.path)));
};

/** A chart panel of a layout from the builder (only what differs from the defaults) */
export const panelOfBuilder = (b: Builder, event: string, title?: string): OverviewBlock => ({
    kind: 'chart',
    title: title || event || 'records',
    event,
    mark: b.mark,
    ...(b.x ? { x: b.x } : {}),
    ...(b.y ? { y: b.y } : {}),
    ...(b.yAggregate ? { aggregate: b.yAggregate } : {}),
    ...(b.color ? { color: b.color } : {}),
    ...(b.column ? { column: b.column } : {}),
    ...(b.row ? { row: b.row } : {}),
    ...(b.logX ? { log_x: true } : {}),
    ...(b.logY ? { log_y: true } : {}),
    ...(b.zero ? { zero: true } : {}),
});

/** The builder of a chart panel; null when the panel gives no field (the page guesses them) */
export const builderOfPanel = (p: Extract<OverviewBlock, { kind: 'chart' }>): Builder | null => {
    if (!p.x && !p.y && p.aggregate !== 'count') return null;
    return {
        ...EMPTY_BUILDER,
        mark: (MARKS as readonly string[]).includes(p.mark || '') ? (p.mark as Builder['mark']) : 'point',
        x: p.x || '',
        y: p.y || '',
        yAggregate: (AGGREGATES as readonly string[]).includes(p.aggregate || '') ? (p.aggregate as Builder['yAggregate']) : '',
        color: p.color || '',
        column: p.column || '',
        row: p.row || '',
        logX: !!p.log_x,
        logY: !!p.log_y,
        zero: !!p.zero,
    };
};
