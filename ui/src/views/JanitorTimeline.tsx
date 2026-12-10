/**
 * The timeline of the Janitor page: when each periodic task (sync, book keeping, ...) ran over the last
 * 24 hours and for how long, one lane per cluster and task (a Gantt chart). Plain SVG: a bar per run,
 * a hover tooltip with the run nearest to the pointer in its lane.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Box, HStack, Spinner, Text } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { getJanitorTimeline } from '../api';
import type { JanitorTimelineRun } from '../types';

const HOURS = 24;
const POLL_MS = 30_000;
const LABEL_W = 200;
const SUMMARY_W = 190;
// the name of the task, after the cluster
const NAME_X = 70;
// at least this many pixels between two time labels
const TICK_PX = 64;
const LANE_H = 24;
const AXIS_H = 22;
// a pointer this close (px) to a bar picks it
const PICK_PX = 6;

type Shown = 'ok' | 'failed' | 'timeout' | 'skipped' | 'running';

/** the status colors of the app (the badges of the Runs table); the shape says it too (see Legend) */
const COLOR: Record<Shown, string> = {
    ok: 'var(--color-status-running)',
    failed: 'var(--color-status-failed)',
    // the orange of the timeout badge (the pending yellow does not show on a light card)
    timeout: 'var(--chakra-colors-orange-500, #dd6b20)',
    skipped: 'var(--color-status-cancelled)',
    running: 'var(--color-status-completed)',
};
const LABEL: Record<Shown, string> = {
    ok: 'ok', failed: 'failed', timeout: 'timed out', skipped: 'skipped (not connected)', running: 'running now',
};
const shown = (status: string): Shown => (status in COLOR ? status as Shown : 'failed');

/** the order of the tasks of a cluster */
const TASK_ORDER = ['full sync', 'job status', 'book_keeping'];

interface Lane {
    key: string;
    cluster: string | null;
    name: string;
    runs: JanitorTimelineRun[];
    total: number;
}

function lanesOf(runs: JanitorTimelineRun[], now: number): Lane[] {
    const byKey = new Map<string, Lane>();
    for (const r of runs) {
        const key = `${r.cluster ?? ''}|${r.name}`;
        let lane = byKey.get(key);
        if (!lane) byKey.set(key, lane = { key, cluster: r.cluster, name: r.name, runs: [], total: 0 });
        lane.runs.push(r);
        lane.total += (r.ended ?? now) - r.started;
    }
    const rank = (name: string) => {
        const i = TASK_ORDER.indexOf(name);
        return i < 0 ? TASK_ORDER.length : i;
    };
    // the clusters by name, the tasks of no cluster (reindex, pruning, ...) last
    return [...byKey.values()].sort((a, b) =>
        (a.cluster === null ? 1 : 0) - (b.cluster === null ? 1 : 0)
        || (a.cluster ?? '').localeCompare(b.cluster ?? '')
        || rank(a.name) - rank(b.name)
        || a.name.localeCompare(b.name));
}

function duration(s: number): string {
    if (s < 1) return `${Math.round(s * 1000)} ms`;
    if (s < 60) return `${s.toFixed(1)} s`;
    if (s < 3600) return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
    return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}

const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: 'numeric' });
const clockSec = (ts: number) => new Date(ts * 1000).toLocaleTimeString();

/** the width of an element, followed as it resizes; a callback ref: the element may come later (after loading) */
function useWidth(): [(el: HTMLElement | null) => void, number] {
    const [el, setEl] = useState<HTMLElement | null>(null);
    const [width, setWidth] = useState(0);
    useEffect(() => {
        if (!el) return;
        const observer = new ResizeObserver(() => setWidth(el.clientWidth));
        observer.observe(el);
        setWidth(el.clientWidth);
        return () => observer.disconnect();
    }, [el]);
    return [setEl, width];
}

/** a bar: ok short, failed / timed out the full lane, skipped an outline, running hatched to now */
const Bar: React.FC<{ x: number; w: number; y: number; status: Shown }> = ({ x, w, y, status }) => {
    const full = status === 'failed' || status === 'timeout';
    const h = full ? LANE_H - 6 : LANE_H - 12;
    const top = y + (LANE_H - h) / 2;
    if (status === 'skipped') {
        return <rect x={x + 0.5} y={top + 0.5} width={Math.max(w - 1, 1)} height={h - 1} fill="none" stroke={COLOR.skipped} strokeWidth={1} />;
    }
    return <rect x={x} y={top} width={w} height={h} rx={w > 4 ? 2 : 0} fill={status === 'running' ? 'url(#timeline-running)' : COLOR[status]} />;
};

const Swatch: React.FC<{ status: Shown }> = ({ status }) => (
    <svg width={22} height={14} aria-hidden>
        <defs>{status === 'running' && <RunningPattern />}</defs>
        <Bar x={2} w={18} y={-5} status={status} />
    </svg>
);

const RunningPattern: React.FC = () => (
    <pattern id="timeline-running" width={4} height={4} patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width={4} height={4} fill={COLOR.running} opacity={0.35} />
        <rect width={2} height={4} fill={COLOR.running} />
    </pattern>
);

const Legend: React.FC<{ present: Set<Shown> }> = ({ present }) => (
    <HStack gap={4} wrap="wrap" fontSize="xs" color="var(--color-text-muted)">
        {(Object.keys(LABEL) as Shown[]).filter(s => s === 'ok' || present.has(s)).map(s => (
            <HStack key={s} gap={1}><Swatch status={s} /><Text as="span">{LABEL[s]}</Text></HStack>
        ))}
    </HStack>
);

interface Hover {
    lane: Lane;
    run: JanitorTimelineRun;
    x: number;
    y: number;
}

export const JanitorTimeline: React.FC = () => {
    const { data, isLoading, error } = useQuery({
        queryKey: ['bujang-janitor-timeline', HOURS],
        queryFn: () => getJanitorTimeline(HOURS),
        refetchInterval: POLL_MS,
    });
    const [boxRef, width] = useWidth();
    const [hover, setHover] = useState<Hover | null>(null);

    const now = data?.now ?? Date.now() / 1000;
    const since = data?.since ?? now - HOURS * 3600;
    const lanes = useMemo(() => lanesOf(data?.runs ?? [], now), [data, now]);
    const present = useMemo(() => new Set((data?.runs ?? []).map(r => shown(r.status))), [data]);

    if (isLoading) return <Spinner />;
    if (error) return <Text color="var(--color-status-failed)">{String((error as Error).message || error)}</Text>;
    if (!lanes.length) {
        return <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">No periodic task ran in the last {HOURS} hours.</Text>;
    }

    const plotW = Math.max(width - LABEL_W - SUMMARY_W, 100);
    const span = now - since;
    const xOf = (ts: number) => LABEL_W + ((ts - since) / span) * plotW;
    const height = AXIS_H + lanes.length * LANE_H;
    // a tick on the hour, every 1, 2, 3, 4, 6 or 12 hours: the first that leaves room for the labels
    const step = 3600 * ([1, 2, 3, 4, 6, 12].find(h => (h * 3600 / span) * plotW >= TICK_PX) ?? 24);
    // local hours: the hour of the time zone, not of UTC
    const offset = new Date(since * 1000).getTimezoneOffset() * 60;
    const ticks: number[] = [];
    for (let t = Math.ceil((since - offset) / step) * step + offset; t <= now; t += step) ticks.push(t);

    const onMove = (e: React.MouseEvent<SVGSVGElement>) => {
        const box = e.currentTarget.getBoundingClientRect();
        const px = e.clientX - box.left;
        const py = e.clientY - box.top;
        const lane = lanes[Math.floor((py - AXIS_H) / LANE_H)];
        if (!lane || px < LABEL_W || px > LABEL_W + plotW) return setHover(null);
        const ts = since + ((px - LABEL_W) / plotW) * span;
        const tol = (PICK_PX / plotW) * span;
        // the run under the pointer, else the nearest within a few pixels
        let best: JanitorTimelineRun | null = null;
        let bestGap = Infinity;
        for (const r of lane.runs) {
            const end = r.ended ?? now;
            const gap = ts < r.started ? r.started - ts : ts > end ? ts - end : 0;
            if (gap < bestGap) { best = r; bestGap = gap; }
        }
        setHover(best && bestGap <= tol ? { lane, run: best, x: px, y: py } : null);
    };

    return (
        <Box>
            <Legend present={present} />
            <Box ref={boxRef} position="relative" mt={2}>
                {width > 0 && (
                    <svg width={width} height={height} role="img" aria-label={`Periodic tasks over the last ${HOURS} hours`}
                         onMouseMove={onMove} onMouseLeave={() => setHover(null)} style={{ display: 'block' }}>
                        <defs><RunningPattern /></defs>
                        {/* time axis: recessive grid, labels on top */}
                        {ticks.map(t => (
                            <g key={t}>
                                <line x1={xOf(t)} x2={xOf(t)} y1={AXIS_H - 4} y2={height} stroke="var(--color-border)" strokeWidth={1} />
                                <text x={xOf(t)} y={AXIS_H - 8} textAnchor="middle" fontSize={11} fill="var(--color-text-muted)">{clock(t)}</text>
                            </g>
                        ))}
                        {lanes.map((lane, i) => {
                            const y = AXIS_H + i * LANE_H;
                            const first = i === 0 || lanes[i - 1].cluster !== lane.cluster;
                            const busy = lane.total / span;
                            return (
                                <g key={lane.key}>
                                    {i % 2 === 1 && <rect x={0} y={y} width={width} height={LANE_H} fill="var(--color-bg-stripe)" />}
                                    {first && i > 0 && <line x1={0} x2={width} y1={y} y2={y} stroke="var(--color-border)" />}
                                    <text x={8} y={y + LANE_H / 2 + 4} fontSize={12} fill="var(--color-text)">
                                        <tspan fontWeight={first ? 600 : 400} opacity={first ? 1 : 0}>{lane.cluster ?? 'local'}</tspan>
                                        <tspan x={NAME_X} fill="var(--color-text-muted)" fontFamily="monospace" fontSize={11}>{lane.name}</tspan>
                                    </text>
                                    {lane.runs.map(r => {
                                        const x = xOf(Math.max(r.started, since));
                                        const w = Math.max(xOf(r.ended ?? now) - x, 1);
                                        return <Bar key={r.id} x={x} w={w} y={y} status={shown(r.status)} />;
                                    })}
                                    <text x={width - 6} y={y + LANE_H / 2 + 4} textAnchor="end" fontSize={11} fill="var(--color-text-muted)">
                                        {lane.runs.length} · {duration(lane.total)}{busy >= 0.001 ? ` · ${(busy * 100).toFixed(1)}%` : ''}
                                    </text>
                                </g>
                            );
                        })}
                        {hover && (
                            <line x1={hover.x} x2={hover.x} y1={AXIS_H} y2={height} stroke="var(--color-text-muted)" strokeDasharray="2 3" pointerEvents="none" />
                        )}
                    </svg>
                )}
                {hover && <HoverCard hover={hover} now={now} width={width} />}
            </Box>
            <Text mt={2} fontSize="xs" color="var(--color-text-muted)">
                Each bar is one run; on the right, the runs of the lane, the time they took and the share of the {HOURS} hours.
                A gap is time with nothing to do (no unfinished job on the cluster: its sync does not run) or a server that was not running.
            </Text>
        </Box>
    );
};

const HoverCard: React.FC<{ hover: Hover; now: number; width: number }> = ({ hover, now, width }) => {
    const { run, lane } = hover;
    const took = (run.ended ?? now) - run.started;
    const left = Math.min(hover.x + 12, width - 260);
    return (
        <Box position="absolute" left={`${Math.max(left, 0)}px`} top={`${hover.y + 14}px`} w="250px" zIndex={2}
             bg="var(--color-bg-card)" border="1px solid var(--color-border)" borderRadius="md" boxShadow="md"
             p={2} fontSize="xs" pointerEvents="none" color="var(--color-text)">
            <HStack justify="space-between" mb={1}>
                <Text fontWeight="semibold">{lane.cluster ?? 'local'} · {run.name}</Text>
                <HStack gap={1}><Swatch status={shown(run.status)} /><Text>{LABEL[shown(run.status)]}</Text></HStack>
            </HStack>
            <Text>{clockSec(run.started)} → {run.ended ? clockSec(run.ended) : 'now'}</Text>
            <Text>took {duration(took)}{run.waited ? `, waited ${duration(run.waited)} for the cluster` : ''}</Text>
            {(run.bytes_in || run.bytes_out) ? <Text>moved ↓ {run.bytes_in ?? 0} B ↑ {run.bytes_out ?? 0} B</Text> : null}
            {run.error && <Text color="var(--color-text-muted)" lineClamp={3}>{run.error}</Text>}
        </Box>
    );
};
