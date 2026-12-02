/** Charts of the JSONL data of a job: the chart builder, its Vega-Lite spec, and the chart itself. */
import React, { useEffect, useRef, useState } from 'react';
import { Alert, Box } from '@chakra-ui/react';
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

/** A Vega-Lite spec rendered with vega-embed (loaded on first use), `rows` as the dataset "rows" */
export const VegaChart: React.FC<{ spec: Record<string, unknown>; rows: Record<string, unknown>[] }> = ({ spec, rows }) => {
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
