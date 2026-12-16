import React, { useMemo } from 'react';
import { Badge, Box, Flex, HStack, Spinner, Text } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { getJobDataRows } from '../api';
import type { ApiError } from '../types';

type Tone = 'good' | 'warn' | 'bad' | 'neutral';

interface KpiCard {
    label: string;
    value: string;
    sub?: string;
    tone: Tone;
}

const TONE_COLOR: Record<Tone, string> = {
    good: '#22c55e',
    warn: '#f59e0b',
    bad: '#ef4444',
    neutral: 'var(--color-border)',
};

const TONE_BADGE: Record<Tone, string> = {
    good: 'green',
    warn: 'orange',
    bad: 'red',
    neutral: 'gray',
};

function num(v: unknown): number | null {
    return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

function fmtLoss(v: number): string {
    return Math.abs(v) >= 100 ? v.toFixed(1) : Math.abs(v) >= 1 ? v.toFixed(3) : v.toFixed(4);
}

export const HealthPanelBody: React.FC<{ jrJobId: string }> = ({ jrJobId }) => {
    const enabled = !!jrJobId && !jrJobId.startsWith('@');

    const { data: trainRows, isLoading: trainLoading } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-health-train', jrJobId],
        queryFn: () => getJobDataRows(jrJobId, { events: ['train'], limit: 5000, order: 'latest' }),
        enabled,
        staleTime: 15_000,
        refetchInterval: 30_000,
        retry: false,
    });

    const { data: valRows } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-health-val', jrJobId],
        queryFn: () => getJobDataRows(jrJobId, { events: ['val'], limit: 1000, order: 'latest' }),
        enabled,
        staleTime: 30_000,
        refetchInterval: 60_000,
        retry: false,
    });

    const { data: timingRows } = useQuery<Record<string, unknown>[], ApiError>({
        queryKey: ['bujang-health-timing', jrJobId],
        queryFn: () => getJobDataRows(jrJobId, { events: ['timing'], limit: 500, order: 'latest' }),
        enabled,
        staleTime: 30_000,
        refetchInterval: 60_000,
        retry: false,
    });

    const cards = useMemo<KpiCard[]>(() => {
        const out: KpiCard[] = [];
        const tRows = (trainRows || []).filter((r) => num(r.step) !== null).sort((a, b) => Number(a.step) - Number(b.step));
        const vRows = (valRows || []).filter((r) => num(r.step) !== null).sort((a, b) => Number(a.step) - Number(b.step));

        // 1. Steps
        const lastTrain = tRows[tRows.length - 1];
        const lastStep = num(lastTrain?.step) ?? num(vRows[vRows.length - 1]?.step);
        if (lastStep !== null) {
            const firstTime = num(tRows[0]?.time);
            const lastTime = num(lastTrain?.time);
            let sub: string | undefined;
            if (firstTime && lastTime && lastTime > firstTime && tRows.length > 1) {
                const stepsDelta = lastStep - Number(tRows[0].step);
                const secs = lastTime - firstTime;
                if (stepsDelta > 0 && secs > 1) {
                    sub = `${(stepsDelta / secs).toFixed(2)} step/s`;
                }
            }
            out.push({ label: 'Step', value: lastStep.toLocaleString(), sub, tone: 'neutral' });
        }

        // 2. Train Loss + recent trend (last 20% of window or 1k steps)
        const lossPoints = tRows.filter((r) => num(r.loss) !== null);
        if (lossPoints.length > 0) {
            const latest = Number(lossPoints[lossPoints.length - 1].loss);
            const refIdx = Math.max(0, Math.floor(lossPoints.length * 0.75));
            const refLoss = Number(lossPoints[refIdx].loss);
            const delta = latest - refLoss;
            const relPct = Math.abs(refLoss) > 1e-6 ? (100 * delta) / Math.abs(refLoss) : 0;
            let tone: Tone = 'neutral';
            if (lossPoints.length >= 10) {
                if (relPct <= -1.0) tone = 'good';
                else if (relPct >= 2.0) tone = 'bad';
                else tone = 'warn';
            }
            const sign = delta > 0 ? '+' : '';
            out.push({
                label: 'Train Loss',
                value: fmtLoss(latest),
                sub: lossPoints.length >= 10 ? `${sign}${relPct.toFixed(1)}% recent` : undefined,
                tone,
            });
        }

        // 3. Val Loss (latest & best)
        const valLossPts = vRows.filter((r) => num(r.loss) !== null);
        if (valLossPts.length > 0) {
            const latestVal = Number(valLossPts[valLossPts.length - 1].loss);
            const bestVal = Math.min(...valLossPts.map((r) => Number(r.loss)));
            const isBest = Math.abs(latestVal - bestVal) <= Math.abs(bestVal) * 0.015;
            out.push({
                label: 'Val Loss',
                value: fmtLoss(latestVal),
                sub: `best ${fmtLoss(bestVal)}`,
                tone: isBest ? 'good' : 'warn',
            });
        }

        // 4. Learning Rate
        const lr = num(lastTrain?.lr);
        if (lr !== null) {
            out.push({ label: 'LR', value: lr.toExponential(1), tone: 'neutral' });
        }

        // 5. Dataloader Wait % (from latest timing snapshot)
        const validTimings = (timingRows || []).filter((r) => typeof r.name === 'string' && num(r.pct) !== null);
        if (validTimings.length > 0) {
            const maxSnap = Math.max(...validTimings.map((r) => num(r.snapshot_id) ?? 0));
            const latestSnap = validTimings.filter((r) => (num(r.snapshot_id) ?? 0) === maxSnap);
            const dlNext = latestSnap.find((r) => r.name === 'dataloader.next');
            if (dlNext && num(dlNext.pct) !== null) {
                const pct = Number(dlNext.pct);
                const avgMs = num(dlNext.avg_ms);
                const tone: Tone = pct >= 50 ? 'bad' : pct >= 30 ? 'warn' : 'good';
                out.push({
                    label: 'Data Wait',
                    value: `${pct.toFixed(0)}%`,
                    sub: avgMs !== null ? `${avgMs.toFixed(0)} ms/batch` : undefined,
                    tone,
                });
            }
        }

        // 6. Noise (loss_std / |loss|)
        const lossStd = num(lastTrain?.loss_std);
        const latestLoss = num(lastTrain?.loss);
        if (lossStd !== null && latestLoss !== null && Math.abs(latestLoss) > 1e-6) {
            const ratio = (100 * lossStd) / Math.abs(latestLoss);
            const tone: Tone = ratio > 25 ? 'bad' : ratio > 12 ? 'warn' : 'good';
            out.push({
                label: 'Loss Noise',
                value: `${ratio.toFixed(1)}%`,
                sub: `σ=${lossStd.toFixed(3)}`,
                tone,
            });
        }

        // 7. Primary Pose / Accuracy metric if present on val
        const lastVal = vRows[vRows.length - 1];
        const mpjpe = num(lastVal?.fk_mpjpe_cm);
        if (mpjpe !== null) {
            const best = Math.min(...vRows.map((r) => num(r.fk_mpjpe_cm)).filter((v): v is number => v !== null));
            out.push({
                label: 'FK MPJPE',
                value: `${mpjpe.toFixed(2)} cm`,
                sub: `best ${best.toFixed(2)} cm`,
                tone: mpjpe <= best * 1.02 ? 'good' : 'warn',
            });
        }
        const rotDeg = num(lastVal?.rot_deg_mean);
        if (rotDeg !== null) {
            const best = Math.min(...vRows.map((r) => num(r.rot_deg_mean)).filter((v): v is number => v !== null));
            out.push({
                label: 'Rot Error',
                value: `${rotDeg.toFixed(1)}°`,
                sub: `best ${best.toFixed(1)}°`,
                tone: rotDeg <= best * 1.02 ? 'good' : 'warn',
            });
        }

        return out;
    }, [trainRows, valRows, timingRows]);

    if (trainLoading && cards.length === 0) {
        return <HStack gap={2}><Spinner size="xs" /><Text fontSize="xs" color="var(--color-text-muted)">Computing run health...</Text></HStack>;
    }
    if (cards.length === 0) {
        return <Text fontSize="xs" color="var(--color-text-muted)">No metrics available yet for health summary.</Text>;
    }

    return (
        <Flex gap={2.5} wrap="wrap">
            {cards.map((c) => (
                <Box
                    key={c.label}
                    flex="1 1 125px"
                    minW="120px"
                    px={3}
                    py={2}
                    borderRadius="md"
                    bg="var(--color-bg-subtle)"
                    border="1px solid var(--color-border)"
                    borderLeftWidth="3px"
                    borderLeftColor={TONE_COLOR[c.tone]}
                >
                    <HStack justify="space-between" gap={1} mb={0.5}>
                        <Text fontSize="2xs" fontWeight="semibold" textTransform="uppercase" letterSpacing="wide" color="var(--color-text-muted)">
                            {c.label}
                        </Text>
                        {c.tone !== 'neutral' && (
                            <Badge size="xs" colorPalette={TONE_BADGE[c.tone]} variant="subtle">
                                {c.tone === 'good' ? 'ok' : c.tone === 'warn' ? 'watch' : 'alert'}
                            </Badge>
                        )}
                    </HStack>
                    <Text fontSize="md" fontWeight="bold" fontFamily="mono" color="var(--color-text)">
                        {c.value}
                    </Text>
                    {c.sub && (
                        <Text fontSize="2xs" color="var(--color-text-muted)" mt={0.5}>
                            {c.sub}
                        </Text>
                    )}
                </Box>
            ))}
        </Flex>
    );
};
