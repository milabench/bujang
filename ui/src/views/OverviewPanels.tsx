/** The panels of a job's Overview layout: the log view and the charts, and the bar saying where the layout comes from. */
import React, { useMemo, useState } from 'react';
import { Alert, Badge, Box, Button, Card, Code, HStack, Input, Spinner, Text, VStack, Wrap } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { LuArrowDown, LuArrowUp, LuX } from 'react-icons/lu';
import { getJobDataRows } from '../api';
import type { ApiError, JobData, JobOverviewLayout, OverviewLayout, OverviewPanel } from '../types';
import {
    FILE_FIELDS,
    ROW_LIMIT,
    VegaChart,
    buildSpec,
    builderOfPanel,
    filesWithEvent,
    guessBuilder,
    mergeFields,
    panelFiles,
    specFields,
} from './dataCharts';

/** Log rows fetched for a log panel */
const LOG_LIMIT = 5000;
const cardProps = { bg: 'var(--color-bg-card)', border: '1px solid', borderColor: 'var(--color-border)' } as const;

const splitFiles = (files?: string) => {
    const list = (files || '').split(',').map((f) => f.trim()).filter(Boolean);
    return list.length ? list : undefined;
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

/** Title, kind and (when editing) the move / remove buttons of a panel */
const PanelFrame: React.FC<{
    title: string;
    kind: string;
    info?: React.ReactNode;
    editing: boolean;
    onMove: (by: number) => void;
    onRemove: () => void;
    children: React.ReactNode;
}> = ({ title, kind, info, editing, onMove, onRemove, children }) => (
    <Card.Root {...cardProps}>
        <Card.Header py={2}>
            <HStack justify="space-between">
                <HStack gap={2}>
                    <Text fontSize="sm" fontWeight="semibold">{title}</Text>
                    <Badge size="xs" variant="subtle">{kind}</Badge>
                    <HStack gap={2} fontSize="xs" color="var(--color-text-muted)">{info}</HStack>
                </HStack>
                {editing && (
                    <HStack gap={0}>
                        <Button size="2xs" variant="ghost" onClick={() => onMove(-1)} title="Move up"><LuArrowUp /></Button>
                        <Button size="2xs" variant="ghost" onClick={() => onMove(1)} title="Move down"><LuArrowDown /></Button>
                        <Button size="2xs" variant="ghost" onClick={onRemove} title="Remove from the layout"><LuX /></Button>
                    </HStack>
                )}
            </HStack>
        </Card.Header>
        <Card.Body pt={0}>{children}</Card.Body>
    </Card.Root>
);

type PanelProps<K extends OverviewPanel['kind']> = {
    jrJobId: string;
    files: JobData['files'];
    panel: Extract<OverviewPanel, { kind: K }>;
    editing: boolean;
    onMove: (by: number) => void;
    onRemove: () => void;
};

/** The log view: the rows of role `log` (the `logging` records of the job) */
export const LogPanel: React.FC<PanelProps<'logs'>> = ({ jrJobId, panel, editing, onMove, onRemove }) => {
    const query = { roles: ['log' as const], files: splitFiles(panel.files), limit: LOG_LIMIT };
    const { data: rows, isFetching, error } = useQuery<Record<string, unknown>[], ApiError>({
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
    const shown = useMemo(() => {
        const needle = search.trim().toLowerCase();
        return (rows || [])
            .filter((r) => levels === null || levels.includes(String(r.level ?? '')))
            .filter((r) => !needle || `${r.logger ?? ''} ${r.message ?? ''}`.toLowerCase().includes(needle))
            .sort((a, b) => (Number(a.time) || 0) - (Number(b.time) || 0));
    }, [rows, levels, search]);

    return (
        <PanelFrame
            title={panel.title || 'Logs'}
            kind="logs"
            editing={editing}
            onMove={onMove}
            onRemove={onRemove}
            info={<>
                {isFetching && <Spinner size="xs" />}
                {rows && <Text>{shown.length} / {rows.length}{rows.length >= LOG_LIMIT ? '+' : ''} records</Text>}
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
                <Input size="xs" w="220px" placeholder="search logger / message" value={search} onChange={(e) => setSearch(e.target.value)} />
            </Wrap>
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            {rows && !rows.length && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No log records. A job writes them with <Code>bujang.logs.setup_jsonl()</Code>.
                </Text>
            )}
            <Box maxH="360px" overflowY="auto" fontFamily="mono" fontSize="xs">
                {shown.map((r, i) => (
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
                            <Text color={levelColor(String(r.level ?? ''))} w="60px" flexShrink={0}>{String(r.level ?? '')}</Text>
                            <Text color="var(--color-text-muted)" flexShrink={0}>{String(r.logger ?? '')}</Text>
                            <Text whiteSpace="pre-wrap" wordBreak="break-word">
                                {String(r.message ?? '')}{r.exception ? ' ▸' : ''}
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

/** A chart of an event: the panel's Vega-Lite spec, else its builder fields, else guessed ones */
export const ChartPanel: React.FC<PanelProps<'chart'>> = ({ jrJobId, files, panel, editing, onMove, onRemove }) => {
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

    const query = useMemo(() => {
        // a built chart: only its fields, only the rows having its x and y; a spec: whole rows
        const wanted = builder && spec ? [...specFields(spec)].filter((f) => !f.startsWith('_') && fieldMap.has(f)) : [];
        const required = builder
            ? [builder.x, builder.yAggregate === 'count' ? '' : builder.y].filter((f) => f && !f.startsWith('_') && fieldMap.has(f))
            : [];
        return {
            files: splitFiles(panel.files),
            events: event ? [event] : undefined,
            fields: wanted.length ? wanted : undefined,
            require: required.length ? required : undefined,
            limit: ROW_LIMIT,
        };
    }, [builder, spec, fieldMap, panel.files, event]);
    const ready = !!spec && fields.length > 0;
    const { data: rows, isFetching, error } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-job-data-rows', jrJobId, query],
        queryFn: () => getJobDataRows(jrJobId, query),
        enabled: ready,
        staleTime: 30_000,
        placeholderData: (previous) => previous,
    });

    return (
        <PanelFrame
            title={panel.title || event || 'records'}
            kind={event ? `chart · ${event}` : 'chart'}
            editing={editing}
            onMove={onMove}
            onRemove={onRemove}
            info={<>
                {isFetching && <Spinner size="xs" />}
                {rows && <Text>{rows.length}{rows.length >= ROW_LIMIT ? '+' : ''} rows</Text>}
            </>}
        >
            {!fields.length && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No <Code>{event || 'records'}</Code> rows in {panel.files ? <Code>{panel.files}</Code> : 'the data files'} of this job.
                </Text>
            )}
            {error && (
                <Alert.Root status="error" mb={2}><Alert.Indicator /><Alert.Description>{error.message}</Alert.Description></Alert.Root>
            )}
            {ready && rows && <VegaChart spec={spec} rows={rows} />}
        </PanelFrame>
    );
};

const SOURCE_TEXT: Record<JobOverviewLayout['source']['kind'], string> = {
    experiment: 'saved for the experiment',
    script: 'saved for the script',
    plugin: 'from the plugin',
    setting: 'the default layout (settings)',
    default: 'the built-in layout',
};

/** Where the layout comes from, and the buttons to edit, save and reset it */
export const LayoutBar: React.FC<{
    found: JobOverviewLayout;
    dirty: boolean;
    editing: boolean;
    saving: boolean;
    onEdit: (on: boolean) => void;
    onSave: (target: 'experiment' | 'script' | 'default') => void;
    onDiscard: () => void;
    onReset: () => void;
}> = ({ found, dirty, editing, saving, onEdit, onSave, onDiscard, onReset }) => {
    const { source, keys } = found;
    const saved = source.kind === 'experiment' || source.kind === 'script';
    return (
        <Card.Root {...cardProps}>
            <Card.Body py={2}>
                <Wrap gap={2} align="center" justify="space-between">
                    <HStack gap={2} fontSize="sm">
                        <Text fontWeight="semibold">Layout</Text>
                        <Text color="var(--color-text-muted)">
                            {SOURCE_TEXT[source.kind]} {source.name && <Code>{source.name}</Code>}
                        </Text>
                        {dirty && <Badge size="xs" colorPalette="orange">not saved</Badge>}
                    </HStack>
                    <Wrap gap={1}>
                        <Button size="xs" variant={editing ? 'solid' : 'outline'} onClick={() => onEdit(!editing)}>
                            {editing ? 'Done' : 'Edit'}
                        </Button>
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
                        {saved && !dirty && (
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

/** The panels of a layout */
export const LayoutPanels: React.FC<{
    jrJobId: string;
    files: JobData['files'];
    layout: OverviewLayout;
    editing: boolean;
    onChange: (layout: OverviewLayout) => void;
}> = ({ jrJobId, files, layout, editing, onChange }) => {
    const move = (i: number, by: number) => {
        const j = i + by;
        if (j < 0 || j >= layout.panels.length) return;
        const panels = [...layout.panels];
        [panels[i], panels[j]] = [panels[j], panels[i]];
        onChange({ panels });
    };
    const remove = (i: number) => onChange({ panels: layout.panels.filter((_, k) => k !== i) });
    if (!layout.panels.length) {
        return (
            <Text fontSize="sm" color="var(--color-text-muted)">
                The layout has no panel: add charts from the explorer below.
            </Text>
        );
    }
    return (
        <VStack align="stretch" gap={4}>
            {layout.panels.map((panel, i) => {
                const props = { jrJobId, files, editing, onMove: (by: number) => move(i, by), onRemove: () => remove(i) };
                // a panel edited or moved starts again (its filters, its rows)
                const key = `${i}:${JSON.stringify(panel)}`;
                return panel.kind === 'logs'
                    ? <LogPanel key={key} {...props} panel={panel} />
                    : <ChartPanel key={key} {...props} panel={panel} />;
            })}
        </VStack>
    );
};
