import React, { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Box, Button, Flex, HStack, Input, Spinner, Text } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { getJobArtifacts, jobArtifactUrl } from '../api';
import type { ApiError, JobArtifacts } from '../types';

export interface ParsedPreviewItem {
    filename: string;
    path: string;
    step: number;
    view: string;
    mtime: number;
    url: string;
}

export interface ParsedPreviews {
    steps: number[];
    views: string[];
    items: Record<string, Record<string, ParsedPreviewItem>>;
}

const PREVIEW_EXT_RE = /\.(png|jpe?g|webp)$/i;
const PREVIEW_RE = /^(?:step|epoch)_(\d+)_(.+)$/i;
const PREVIEW_STEP_ONLY_RE = /^(?:step|epoch)_(\d+)$/i;
const DEFAULT_ROW_SCALE = 55;
const DEFAULT_SINGLE_SCALE = 65;
const SCALE_PRESETS = [25, 40, 55, 75, 100];

function clampScale(value: unknown, fallback: number): number {
    const n = typeof value === 'number' ? value : Number(value);
    if (!Number.isFinite(n)) return fallback;
    return Math.max(25, Math.min(100, Math.round(n)));
}

function globToRegex(pattern: string): RegExp {
    const escaped = pattern.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.');
    return new RegExp(`^${escaped}$`, 'i');
}

export function filterPreviewViews(views: string[], globSpec?: string): string[] {
    const raw = (globSpec ?? '').trim();
    if (!raw) return views;
    const parts = raw
        .split(',')
        .map((p) => p.trim())
        .filter(Boolean);
    if (parts.length === 0) return views;
    const positive = parts.filter((p) => !p.startsWith('!')).map(globToRegex);
    const negative = parts
        .filter((p) => p.startsWith('!') && p.length > 1)
        .map((p) => globToRegex(p.slice(1)));
    return views.filter((v) => {
        const posOk = positive.length === 0 || positive.some((re) => re.test(v));
        const negOk = negative.every((re) => !re.test(v));
        return posOk && negOk;
    });
}

function parsePreviewArtifacts(jrJobId: string, data?: JobArtifacts, folder?: string): ParsedPreviews {
    const files = data?.files ?? [];
    const items: Record<string, Record<string, ParsedPreviewItem>> = {};
    const stepsSet = new Set<number>();
    const folderPrefix = (folder ?? '').replace(/^\/+|\/+$/g, '').toLowerCase();

    // Prefer files inside a `previews/` subdirectory when present unless `folder` overrides
    const imageFiles = files.filter((f) => PREVIEW_EXT_RE.test(f.path));
    const hasPreviewsSubdir = !folderPrefix && imageFiles.some((f) => /(^|\/)previews\//i.test(f.path));
    const filtered = imageFiles.filter((f) => {
        const lower = f.path.toLowerCase();
        if (folderPrefix) return lower.includes(folderPrefix);
        return hasPreviewsSubdir ? /(^|\/)previews\//i.test(lower) : true;
    });

    for (const f of filtered) {
        const filename = f.path.split('/').pop() || f.path;
        const stem = filename.replace(PREVIEW_EXT_RE, '');
        let step = 0;
        let view = stem;
        const m = PREVIEW_RE.exec(stem);
        if (m) {
            step = Number(m[1]);
            view = m[2];
        } else {
            const m2 = PREVIEW_STEP_ONLY_RE.exec(stem);
            if (m2) {
                step = Number(m2[1]);
                view = 'default';
            }
        }
        stepsSet.add(step);
        const url = jobArtifactUrl(jrJobId, f.path);
        if (!items[view]) items[view] = {};
        items[view][String(step)] = {
            filename,
            path: f.path,
            step,
            view,
            mtime: f.mtime ?? 0,
            url,
        };
    }

    return {
        steps: [...stepsSet].sort((a, b) => b - a),
        views: Object.keys(items).sort(),
        items,
    };
}

export function useJobPreviewArtifacts(jrJobId: string, folder?: string) {
    const query = useQuery<JobArtifacts, ApiError>({
        queryKey: ['bujang-job-artifacts', jrJobId],
        queryFn: () => getJobArtifacts(jrJobId),
        enabled: !!jrJobId && !jrJobId.startsWith('@'),
        staleTime: 15_000,
        refetchInterval: 15_000,
        refetchOnWindowFocus: false,
        retry: false,
    });
    const parsed = useMemo(() => parsePreviewArtifacts(jrJobId, query.data, folder), [jrJobId, query.data, folder]);
    return { ...query, parsed };
}

export const PreviewLightboxModal: React.FC<{
    entries: { view: string; item: ParsedPreviewItem }[];
    index: number;
    onIndexChange?: (next: number) => void;
    onClose: () => void;
}> = ({ entries, index, onIndexChange, onClose }) => {
    const safeIndex = Math.max(0, Math.min(entries.length - 1, index));
    const current = entries[safeIndex];
    const hasPrev = safeIndex > 0;
    const hasNext = safeIndex < entries.length - 1;

    useEffect(() => {
        const onKeyDown = (e: KeyboardEvent) => {
            if (e.key === 'Escape') onClose();
            else if (e.key === 'ArrowLeft' && hasPrev && onIndexChange) onIndexChange(safeIndex - 1);
            else if (e.key === 'ArrowRight' && hasNext && onIndexChange) onIndexChange(safeIndex + 1);
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [onClose, onIndexChange, safeIndex, hasPrev, hasNext]);

    if (!current || typeof document === 'undefined') return null;
    const src = `${current.item.url}${current.item.url.includes('?') ? '&' : '?'}v=${Math.floor(current.item.mtime)}`;

    return createPortal(
        <Box
            role="dialog"
            aria-modal="true"
            onClick={onClose}
            style={{
                position: 'fixed',
                inset: 0,
                zIndex: 2000,
                backgroundColor: 'rgba(0, 0, 0, 0.82)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                padding: '20px',
            }}
        >
            <Box
                onClick={(e) => e.stopPropagation()}
                borderRadius="lg"
                overflow="hidden"
                style={{
                    backgroundColor: 'var(--color-bg-card)',
                    border: '1px solid var(--color-border)',
                    maxWidth: '94vw',
                    maxHeight: '92vh',
                    display: 'flex',
                    flexDirection: 'column',
                }}
            >
                <Flex
                    px={3}
                    py={2}
                    gap={3}
                    align="center"
                    style={{
                        borderBottom: '1px solid var(--color-border)',
                        backgroundColor: 'var(--color-bg-subtle)',
                    }}
                >
                    <Text fontSize="sm" fontWeight="semibold" color="var(--color-text)">
                        {current.view}
                    </Text>
                    <Text fontSize="xs" color="var(--color-text-muted)">
                        step {current.item.step} · {current.item.filename}
                    </Text>
                    <HStack gap={1} ml="auto">
                        {entries.length > 1 && onIndexChange && (
                            <>
                                <Text fontSize="xs" mr={1} color="var(--color-text-muted)">
                                    {safeIndex + 1} / {entries.length}
                                </Text>
                                <Button size="xs" variant="outline" disabled={!hasPrev} onClick={() => onIndexChange(safeIndex - 1)}>
                                    ◀
                                </Button>
                                <Button size="xs" variant="outline" disabled={!hasNext} onClick={() => onIndexChange(safeIndex + 1)}>
                                    ▶
                                </Button>
                            </>
                        )}
                        <a
                            href={src}
                            target="_blank"
                            rel="noopener noreferrer"
                            style={{
                                fontSize: '0.75rem',
                                padding: '2px 8px',
                                borderRadius: '6px',
                                border: '1px solid var(--color-border)',
                                color: 'var(--color-text)',
                                textDecoration: 'none',
                            }}
                        >
                            Raw ↗
                        </a>
                        <Button size="xs" variant="outline" onClick={onClose}>
                            ✕
                        </Button>
                    </HStack>
                </Flex>
                <Box
                    p={3}
                    overflow="auto"
                    style={{
                        backgroundColor: 'var(--color-bg-page)',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                    }}
                >
                    <img
                        src={src}
                        alt={`${current.view} at step ${current.item.step}`}
                        style={{
                            display: 'block',
                            maxWidth: '90vw',
                            maxHeight: '80vh',
                            width: 'auto',
                            height: 'auto',
                            objectFit: 'contain',
                        }}
                    />
                </Box>
            </Box>
        </Box>,
        document.body,
    );
};

const selectStyle: React.CSSProperties = {
    backgroundColor: 'var(--color-input-bg)',
    color: 'var(--color-text)',
    border: '1px solid var(--color-input-border)',
    borderRadius: '6px',
    padding: '2px 8px',
    fontSize: '0.8rem',
};

export const PreviewRowBody: React.FC<{
    jrJobId: string;
    step?: number | 'latest';
    scale?: number;
    glob?: string;
    views?: string[];
    folder?: string;
    title?: string;
    editing: boolean;
    onChange: (patch: { title?: string; glob?: string; step?: number | 'latest'; scale?: number }) => void;
}> = ({ jrJobId, step, scale, glob, views, folder, title, editing, onChange }) => {
    const { parsed, isLoading, error } = useJobPreviewArtifacts(jrJobId, folder);
    const allViews = parsed.views;

    const visibleViews = useMemo(() => {
        let matched = filterPreviewViews(allViews, glob);
        if (Array.isArray(views) && views.length > 0) {
            const wanted = views.filter((v) => matched.includes(v));
            if (wanted.length > 0) matched = wanted;
        }
        return matched;
    }, [allViews, glob, views]);

    const availableSteps = useMemo(() => {
        if (visibleViews.length === 0) return parsed.steps;
        const set = new Set<number>();
        for (const v of visibleViews) {
            for (const s of Object.keys(parsed.items[v] || {})) set.add(Number(s));
        }
        return [...set].sort((a, b) => b - a);
    }, [parsed, visibleViews]);

    const [selectedStep, setSelectedStep] = useState<string>(
        step !== undefined && step !== 'latest' ? String(step) : 'latest',
    );
    const [selectedScale, setSelectedScale] = useState<number>(clampScale(scale, DEFAULT_ROW_SCALE));
    const [editTitle, setEditTitle] = useState<string>(title ?? 'Previews');
    const [editGlob, setEditGlob] = useState<string>(glob ?? '');
    const [lightboxIdx, setLightboxIdx] = useState<number | null>(null);

    useEffect(() => {
        if (step !== undefined) setSelectedStep(step === 'latest' ? 'latest' : String(step));
    }, [step]);
    useEffect(() => {
        if (scale !== undefined) setSelectedScale(clampScale(scale, DEFAULT_ROW_SCALE));
    }, [scale]);

    const latestStep = availableSteps[0];
    const resolvedStep =
        selectedStep === 'latest'
            ? latestStep
            : availableSteps.includes(Number(selectedStep))
                ? Number(selectedStep)
                : latestStep;
    const stepIdx = resolvedStep !== undefined ? availableSteps.indexOf(resolvedStep) : -1;

    const rowItems = useMemo(() => {
        if (resolvedStep === undefined) return [];
        const stepKey = String(resolvedStep);
        return visibleViews
            .map((v) => ({ view: v, item: parsed.items[v]?.[stepKey] }))
            .filter((e): e is { view: string; item: ParsedPreviewItem } => !!e.item);
    }, [parsed, resolvedStep, visibleViews]);

    const handleStepChange = (next: string) => {
        setSelectedStep(next);
        if (editing) onChange({ step: next === 'latest' ? 'latest' : Number(next) });
    };

    const handleScaleChange = (next: number) => {
        const clamped = clampScale(next, DEFAULT_ROW_SCALE);
        setSelectedScale(clamped);
        if (editing) onChange({ scale: clamped });
    };

    if (isLoading) return <HStack gap={2}><Spinner size="xs" /><Text fontSize="sm" color="var(--color-text-muted)">Loading previews...</Text></HStack>;
    if (error) return <Text fontSize="sm" color="red.400">Failed to load previews: {error.message}</Text>;

    const tileHeight = Math.round(selectedScale * 3.8);

    return (
        <Box>
            {editing && (
                <Flex gap={2} mb={2} wrap="wrap" align="center">
                    <Input
                        size="xs"
                        w="180px"
                        placeholder="Block title"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        onBlur={() => onChange({ title: editTitle.trim() || 'Previews' })}
                    />
                    <Input
                        size="xs"
                        w="240px"
                        fontFamily="mono"
                        placeholder="glob: worst_*, best_*, !worst_*"
                        value={editGlob}
                        onChange={(e) => setEditGlob(e.target.value)}
                        onBlur={() => onChange({ glob: editGlob.trim() || undefined })}
                    />
                </Flex>
            )}

            {allViews.length === 0 ? (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No preview images found in job artifacts yet.
                </Text>
            ) : (
                <>
                    <Flex gap={2} mb={2} align="center" wrap="wrap">
                        <select
                            aria-label="Preview step"
                            value={selectedStep}
                            onChange={(e) => handleStepChange(e.target.value)}
                            style={selectStyle}
                        >
                            <option value="latest">Latest{latestStep !== undefined ? ` (step ${latestStep})` : ''}</option>
                            {availableSteps.map((s) => (
                                <option key={s} value={String(s)}>step {s}</option>
                            ))}
                        </select>
                        <HStack gap={1}>
                            <Button
                                size="xs"
                                variant="outline"
                                disabled={stepIdx < 0 || stepIdx >= availableSteps.length - 1}
                                onClick={() => {
                                    const older = availableSteps[stepIdx + 1];
                                    if (older !== undefined) handleStepChange(String(older));
                                }}
                                title="Previous (older) step"
                            >
                                ◀
                            </Button>
                            <Button
                                size="xs"
                                variant="outline"
                                disabled={stepIdx <= 0}
                                onClick={() => {
                                    const newer = availableSteps[stepIdx - 1];
                                    if (newer !== undefined) handleStepChange(newer === latestStep ? 'latest' : String(newer));
                                }}
                                title="Next (newer) step"
                            >
                                ▶
                            </Button>
                        </HStack>
                        <select
                            aria-label="Preview row size"
                            value={String(selectedScale)}
                            onChange={(e) => handleScaleChange(Number(e.target.value))}
                            style={selectStyle}
                        >
                            {(!SCALE_PRESETS.includes(selectedScale)
                                ? [...SCALE_PRESETS, selectedScale].sort((a, b) => a - b)
                                : SCALE_PRESETS
                            ).map((pct) => (
                                <option key={pct} value={String(pct)}>{pct}%</option>
                            ))}
                        </select>
                        <Text fontSize="xs" ml="auto" color="var(--color-text-muted)">
                            {rowItems.length} view{rowItems.length === 1 ? '' : 's'}
                            {resolvedStep !== undefined ? ` · step ${resolvedStep}` : ''}
                        </Text>
                    </Flex>

                    {rowItems.length > 0 ? (
                        <>
                            <Flex gap={2} overflowX="auto" pb={1} align="flex-start" style={{ flexWrap: 'nowrap' }}>
                                {rowItems.map(({ view, item }, idx) => (
                                    <Box
                                        key={view}
                                        flex="0 0 auto"
                                        borderRadius="md"
                                        overflow="hidden"
                                        border="1px solid var(--color-border)"
                                        bg="var(--color-bg-subtle)"
                                    >
                                        <Box px={2} py={1} borderBottom="1px solid var(--color-border)" bg="var(--color-bg-card)">
                                            <Text fontSize="xs" fontWeight="medium" whiteSpace="nowrap" color="var(--color-text)">
                                                {view}
                                            </Text>
                                        </Box>
                                        <Box
                                            onClick={() => setLightboxIdx(idx)}
                                            title={`${item.filename} — click to enlarge`}
                                            style={{ display: 'block', cursor: 'zoom-in' }}
                                        >
                                            <img
                                                src={`${item.url}${item.url.includes('?') ? '&' : '?'}v=${Math.floor(item.mtime)}`}
                                                alt={`${view} at step ${item.step}`}
                                                style={{ display: 'block', height: `${tileHeight}px`, width: 'auto', objectFit: 'contain' }}
                                            />
                                        </Box>
                                    </Box>
                                ))}
                            </Flex>
                            {lightboxIdx !== null && (
                                <PreviewLightboxModal
                                    entries={rowItems}
                                    index={lightboxIdx}
                                    onIndexChange={setLightboxIdx}
                                    onClose={() => setLightboxIdx(null)}
                                />
                            )}
                        </>
                    ) : (
                        <Text fontSize="sm" color="var(--color-text-muted)">
                            No preview images match{glob ? ` "${glob}"` : ''} for step {resolvedStep}.
                        </Text>
                    )}
                </>
            )}
        </Box>
    );
};

export const PreviewSingleBody: React.FC<{
    jrJobId: string;
    view?: string;
    viewIndex?: number;
    step?: number | 'latest';
    scale?: number;
    glob?: string;
    folder?: string;
    title?: string;
    editing: boolean;
    onChange: (patch: { title?: string; glob?: string; view?: string; step?: number | 'latest'; scale?: number }) => void;
}> = ({ jrJobId, view, viewIndex, step, scale, glob, folder, title, editing, onChange }) => {
    const { parsed, isLoading, error } = useJobPreviewArtifacts(jrJobId, folder);
    const views = useMemo(() => filterPreviewViews(parsed.views, glob), [parsed.views, glob]);

    const defaultView = useMemo(() => {
        if (view && views.includes(view)) return view;
        if (views.length === 0) return '';
        return views[(typeof viewIndex === 'number' ? viewIndex : 0) % views.length];
    }, [view, viewIndex, views]);

    const [selectedView, setSelectedView] = useState<string>(view ?? '');
    const [selectedStep, setSelectedStep] = useState<string>(
        step !== undefined && step !== 'latest' ? String(step) : 'latest',
    );
    const [selectedScale, setSelectedScale] = useState<number>(clampScale(scale, DEFAULT_SINGLE_SCALE));
    const [editTitle, setEditTitle] = useState<string>(title ?? 'Preview');
    const [editGlob, setEditGlob] = useState<string>(glob ?? '');
    const [lightboxOpen, setLightboxOpen] = useState(false);

    const activeView = selectedView && views.includes(selectedView) ? selectedView : defaultView;
    const viewItems = activeView ? parsed.items[activeView] ?? {} : {};
    const availableSteps = useMemo(() => Object.keys(viewItems).map(Number).sort((a, b) => b - a), [viewItems]);
    const latestStep = availableSteps[0];
    const resolvedStep =
        selectedStep === 'latest'
            ? latestStep
            : availableSteps.includes(Number(selectedStep))
                ? Number(selectedStep)
                : latestStep;
    const activeItem = resolvedStep !== undefined ? viewItems[String(resolvedStep)] : undefined;
    const stepIdx = resolvedStep !== undefined ? availableSteps.indexOf(resolvedStep) : -1;

    if (isLoading) return <HStack gap={2}><Spinner size="xs" /><Text fontSize="sm" color="var(--color-text-muted)">Loading previews...</Text></HStack>;
    if (error) return <Text fontSize="sm" color="red.400">Failed to load previews: {error.message}</Text>;

    return (
        <Box>
            {editing && (
                <Flex gap={2} mb={2} wrap="wrap" align="center">
                    <Input
                        size="xs"
                        w="160px"
                        placeholder="Block title"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        onBlur={() => onChange({ title: editTitle.trim() || 'Preview' })}
                    />
                    <Input
                        size="xs"
                        w="220px"
                        fontFamily="mono"
                        placeholder="glob: worst_*, best_*"
                        value={editGlob}
                        onChange={(e) => setEditGlob(e.target.value)}
                        onBlur={() => onChange({ glob: editGlob.trim() || undefined })}
                    />
                </Flex>
            )}
            {views.length === 0 ? (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    No preview images found{glob ? ` matching "${glob}"` : ''}.
                </Text>
            ) : (
                <>
                    <Flex gap={2} mb={2} align="center" wrap="wrap">
                        <select
                            aria-label="Preview view"
                            value={activeView}
                            onChange={(e) => {
                                setSelectedView(e.target.value);
                                if (editing) onChange({ view: e.target.value });
                            }}
                            style={selectStyle}
                        >
                            {views.map((v) => <option key={v} value={v}>{v}</option>)}
                        </select>
                        <select
                            aria-label="Preview step"
                            value={selectedStep}
                            onChange={(e) => {
                                setSelectedStep(e.target.value);
                                if (editing) onChange({ step: e.target.value === 'latest' ? 'latest' : Number(e.target.value) });
                            }}
                            style={selectStyle}
                        >
                            <option value="latest">Latest{latestStep !== undefined ? ` (step ${latestStep})` : ''}</option>
                            {availableSteps.map((s) => <option key={s} value={String(s)}>step {s}</option>)}
                        </select>
                        <HStack gap={1}>
                            <Button
                                size="xs"
                                variant="outline"
                                disabled={stepIdx < 0 || stepIdx >= availableSteps.length - 1}
                                onClick={() => {
                                    const older = availableSteps[stepIdx + 1];
                                    if (older !== undefined) setSelectedStep(String(older));
                                }}
                            >
                                ◀
                            </Button>
                            <Button
                                size="xs"
                                variant="outline"
                                disabled={stepIdx <= 0}
                                onClick={() => {
                                    const newer = availableSteps[stepIdx - 1];
                                    if (newer !== undefined) setSelectedStep(newer === latestStep ? 'latest' : String(newer));
                                }}
                            >
                                ▶
                            </Button>
                        </HStack>
                        <select
                            aria-label="Preview size"
                            value={String(selectedScale)}
                            onChange={(e) => {
                                const clamped = clampScale(Number(e.target.value), DEFAULT_SINGLE_SCALE);
                                setSelectedScale(clamped);
                                if (editing) onChange({ scale: clamped });
                            }}
                            style={selectStyle}
                        >
                            {SCALE_PRESETS.map((pct) => <option key={pct} value={String(pct)}>{pct}%</option>)}
                        </select>
                    </Flex>
                    {activeItem && (
                        <>
                            <Box
                                borderRadius="md"
                                overflow="hidden"
                                border="1px solid var(--color-border)"
                                bg="var(--color-bg-subtle)"
                                p={1}
                                onClick={() => setLightboxOpen(true)}
                                style={{ cursor: 'zoom-in' }}
                                title="Click to enlarge"
                            >
                                <img
                                    src={`${activeItem.url}${activeItem.url.includes('?') ? '&' : '?'}v=${Math.floor(activeItem.mtime)}`}
                                    alt={`${activeView} at step ${activeItem.step}`}
                                    style={{
                                        display: 'block',
                                        margin: '0 auto',
                                        width: 'auto',
                                        height: 'auto',
                                        maxWidth: `${selectedScale}%`,
                                        maxHeight: `${Math.round(selectedScale * 6)}px`,
                                        objectFit: 'contain',
                                    }}
                                />
                            </Box>
                            {lightboxOpen && (
                                <PreviewLightboxModal
                                    entries={[{ view: activeView, item: activeItem }]}
                                    index={0}
                                    onClose={() => setLightboxOpen(false)}
                                />
                            )}
                        </>
                    )}
                </>
            )}
        </Box>
    );
};

export const PreviewCompareBody: React.FC<{
    jrJobId: string;
    view?: string;
    stepA?: number | 'earliest';
    stepB?: number | 'latest';
    scale?: number;
    glob?: string;
    folder?: string;
    title?: string;
    editing: boolean;
    onChange: (patch: {
        title?: string;
        glob?: string;
        view?: string;
        stepA?: number | 'earliest';
        stepB?: number | 'latest';
        scale?: number;
    }) => void;
}> = ({ jrJobId, view, stepA, stepB, scale, glob, folder, title, editing, onChange }) => {
    const { parsed, isLoading, error } = useJobPreviewArtifacts(jrJobId, folder);
    const views = useMemo(() => filterPreviewViews(parsed.views, glob), [parsed.views, glob]);

    const [selectedView, setSelectedView] = useState<string>(view ?? '');
    const activeView = selectedView && views.includes(selectedView) ? selectedView : (views[0] ?? '');
    const viewItems = activeView ? parsed.items[activeView] ?? {} : {};
    const availableSteps = useMemo(() => Object.keys(viewItems).map(Number).sort((a, b) => b - a), [viewItems]);

    const latestStep = availableSteps[0];
    const earliestStep = availableSteps[availableSteps.length - 1];

    const [selA, setSelA] = useState<string>(stepA !== undefined && stepA !== 'earliest' ? String(stepA) : 'earliest');
    const [selB, setSelB] = useState<string>(stepB !== undefined && stepB !== 'latest' ? String(stepB) : 'latest');
    const [selectedScale, setSelectedScale] = useState<number>(clampScale(scale, DEFAULT_SINGLE_SCALE));
    const [split, setSplit] = useState<number>(50);
    const [editTitle, setEditTitle] = useState<string>(title ?? 'Before / After Preview');
    const [editGlob, setEditGlob] = useState<string>(glob ?? '');

    const resolvedA = selA === 'earliest' ? earliestStep : availableSteps.includes(Number(selA)) ? Number(selA) : earliestStep;
    const resolvedB = selB === 'latest' ? latestStep : availableSteps.includes(Number(selB)) ? Number(selB) : latestStep;
    const itemA = resolvedA !== undefined ? viewItems[String(resolvedA)] : undefined;
    const itemB = resolvedB !== undefined ? viewItems[String(resolvedB)] : undefined;

    if (isLoading) return <HStack gap={2}><Spinner size="xs" /><Text fontSize="sm" color="var(--color-text-muted)">Loading previews...</Text></HStack>;
    if (error) return <Text fontSize="sm" color="red.400">Failed to load previews: {error.message}</Text>;

    const maxH = Math.round(selectedScale * 5.5);

    return (
        <Box>
            {editing && (
                <Flex gap={2} mb={2} wrap="wrap" align="center">
                    <Input
                        size="xs"
                        w="180px"
                        placeholder="Block title"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        onBlur={() => onChange({ title: editTitle.trim() || 'Before / After Preview' })}
                    />
                    <Input
                        size="xs"
                        w="220px"
                        fontFamily="mono"
                        placeholder="glob filter (optional)"
                        value={editGlob}
                        onChange={(e) => setEditGlob(e.target.value)}
                        onBlur={() => onChange({ glob: editGlob.trim() || undefined })}
                    />
                </Flex>
            )}
            {views.length === 0 ? (
                <Text fontSize="sm" color="var(--color-text-muted)">No preview images available to compare yet.</Text>
            ) : (
                <>
                    <Flex gap={2} mb={2} align="center" wrap="wrap">
                        <select
                            aria-label="Compare view"
                            value={activeView}
                            onChange={(e) => {
                                setSelectedView(e.target.value);
                                if (editing) onChange({ view: e.target.value });
                            }}
                            style={selectStyle}
                        >
                            {views.map((v) => <option key={v} value={v}>{v}</option>)}
                        </select>
                        <Text fontSize="xs" color="var(--color-text-muted)">Before:</Text>
                        <select
                            aria-label="Before step"
                            value={selA}
                            onChange={(e) => {
                                setSelA(e.target.value);
                                if (editing) onChange({ stepA: e.target.value === 'earliest' ? 'earliest' : Number(e.target.value) });
                            }}
                            style={selectStyle}
                        >
                            <option value="earliest">Earliest{earliestStep !== undefined ? ` (${earliestStep})` : ''}</option>
                            {availableSteps.map((s) => <option key={s} value={String(s)}>step {s}</option>)}
                        </select>
                        <Text fontSize="xs" color="var(--color-text-muted)">After:</Text>
                        <select
                            aria-label="After step"
                            value={selB}
                            onChange={(e) => {
                                setSelB(e.target.value);
                                if (editing) onChange({ stepB: e.target.value === 'latest' ? 'latest' : Number(e.target.value) });
                            }}
                            style={selectStyle}
                        >
                            <option value="latest">Latest{latestStep !== undefined ? ` (${latestStep})` : ''}</option>
                            {availableSteps.map((s) => <option key={s} value={String(s)}>step {s}</option>)}
                        </select>
                        <select
                            aria-label="Compare scale"
                            value={String(selectedScale)}
                            onChange={(e) => {
                                const clamped = clampScale(Number(e.target.value), DEFAULT_SINGLE_SCALE);
                                setSelectedScale(clamped);
                                if (editing) onChange({ scale: clamped });
                            }}
                            style={selectStyle}
                        >
                            {SCALE_PRESETS.map((pct) => <option key={pct} value={String(pct)}>{pct}%</option>)}
                        </select>
                    </Flex>

                    {itemA && itemB ? (
                        <Box>
                            <Box
                                position="relative"
                                display="inline-block"
                                maxW="100%"
                                borderRadius="md"
                                overflow="hidden"
                                border="1px solid var(--color-border)"
                                bg="var(--color-bg-subtle)"
                                userSelect="none"
                            >
                                {/* After (right side / base layer) */}
                                <img
                                    src={`${itemB.url}${itemB.url.includes('?') ? '&' : '?'}v=${Math.floor(itemB.mtime)}`}
                                    alt={`After step ${itemB.step}`}
                                    style={{ display: 'block', maxHeight: `${maxH}px`, width: 'auto', objectFit: 'contain' }}
                                />
                                {/* Before (left side clipped to split%) */}
                                <Box
                                    position="absolute"
                                    top={0}
                                    left={0}
                                    right={0}
                                    bottom={0}
                                    style={{ clipPath: `inset(0 ${100 - split}% 0 0)` }}
                                >
                                    <img
                                        src={`${itemA.url}${itemA.url.includes('?') ? '&' : '?'}v=${Math.floor(itemA.mtime)}`}
                                        alt={`Before step ${itemA.step}`}
                                        style={{ display: 'block', width: '100%', height: '100%', objectFit: 'contain' }}
                                    />
                                </Box>
                                {/* Vertical divider line */}
                                <Box
                                    position="absolute"
                                    top={0}
                                    bottom={0}
                                    left={`${split}%`}
                                    w="2px"
                                    bg="white"
                                    boxShadow="0 0 4px rgba(0,0,0,0.8)"
                                    pointerEvents="none"
                                />
                                <Box position="absolute" top={2} left={2} px={2} py={0.5} borderRadius="sm" bg="rgba(0,0,0,0.65)" color="white" fontSize="2xs">
                                    Before · step {itemA.step}
                                </Box>
                                <Box position="absolute" top={2} right={2} px={2} py={0.5} borderRadius="sm" bg="rgba(0,0,0,0.65)" color="white" fontSize="2xs">
                                    After · step {itemB.step}
                                </Box>
                            </Box>
                            <Flex align="center" gap={2} mt={2} maxW="420px">
                                <Text fontSize="xs" color="var(--color-text-muted)">Wipe</Text>
                                <input
                                    type="range"
                                    min={0}
                                    max={100}
                                    value={split}
                                    onChange={(e) => setSplit(Number(e.target.value))}
                                    style={{ flex: 1 }}
                                />
                                <Text fontSize="xs" fontFamily="mono" color="var(--color-text-muted)">{split}%</Text>
                            </Flex>
                        </Box>
                    ) : (
                        <Text fontSize="sm" color="var(--color-text-muted)">Need at least one preview image to compare.</Text>
                    )}
                </>
            )}
        </Box>
    );
};
