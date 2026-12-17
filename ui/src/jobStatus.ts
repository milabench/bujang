import { useEffect, useState } from 'react';

/**
 * The color of a job state (Chakra color palette name), the same on every page: the badge of the jobs
 * list, the job page, the steps of a pipeline. Completed is green, every other kind of state has its own.
 */

/** slurm's short state codes (squeue %t) */
const SHORT: Record<string, string> = {
    CD: 'COMPLETED', R: 'RUNNING', PD: 'PENDING', F: 'FAILED', CA: 'CANCELLED', TO: 'TIMEOUT',
    CG: 'COMPLETING', CF: 'CONFIGURING', S: 'SUSPENDED', RQ: 'REQUEUED', PR: 'PREEMPTED',
    NF: 'NODE_FAIL', BF: 'BOOT_FAIL', OOM: 'OUT_OF_MEMORY', DL: 'DEADLINE',
};

const PALETTE: Record<string, string> = {
    COMPLETED: 'green',
    // running
    RUNNING: 'blue', COMPLETING: 'blue', CONFIGURING: 'blue',
    // waiting for resources
    PENDING: 'yellow', STARTING: 'yellow', SUBMITTED: 'yellow',
    // waiting for something else (a release, a requeue)
    HELD: 'orange', REQUEUED: 'orange', SUSPENDED: 'orange',
    // failed
    FAILED: 'red', NODE_FAIL: 'red', BOOT_FAIL: 'red', OUT_OF_MEMORY: 'red', DEPENDENCY_FAILED: 'red', LOST: 'red',
    // ran out of time
    TIMEOUT: 'pink', DEADLINE: 'pink',
    // taken away by the scheduler
    PREEMPTED: 'purple',
    CANCELLED: 'gray',
};

export const statusPalette = (status?: string | null): string => {
    const upper = (status ?? '').toUpperCase().trim();
    return PALETTE[SHORT[upper] ?? upper] ?? 'gray';
};

/**
 * The order of the states when the jobs are sorted by status: what needs attention first (running, then
 * waiting), then what ended badly, then what was cancelled, then what completed. Unknown states before completed.
 */
const RANK: Record<string, number> = {
    RUNNING: 0, COMPLETING: 0, CONFIGURING: 0,
    PENDING: 1, STARTING: 1, SUBMITTED: 1,
    HELD: 2, REQUEUED: 2, SUSPENDED: 2,
    FAILED: 3, NODE_FAIL: 3, BOOT_FAIL: 3, OUT_OF_MEMORY: 3, DEPENDENCY_FAILED: 3, LOST: 3,
    TIMEOUT: 3, DEADLINE: 3, PREEMPTED: 3,
    CANCELLED: 4,
    COMPLETED: 6,
};
const UNKNOWN_RANK = 5;

export const statusRank = (status?: string | null): number => {
    const upper = (status ?? '').toUpperCase().trim();
    // sacct writes "CANCELLED by 1234"
    const state = SHORT[upper] ?? upper.split(/\s/)[0];
    return RANK[state] ?? UNKNOWN_RANK;
};

export const GROUP_PALETTES = [
    'purple',
    'teal',
    'blue',
    'green',
    'orange',
    'pink',
    'cyan',
    'yellow',
    'red',
    'gray',
] as const;

export const GROUP_SWATCH_HEX: Record<string, string> = {
    purple: '#9f7aea',
    teal: '#38b2ac',
    blue: '#4299e1',
    green: '#48bb78',
    orange: '#ed8936',
    pink: '#ed64a6',
    cyan: '#0bc5ea',
    yellow: '#ecc94b',
    red: '#f56565',
    gray: '#a0aec0',
};

const GROUP_COLORS_KEY = 'bujang-group-colors';
const GROUP_COLORS_EVENT = 'bujang-group-colors-changed';
let defaultGroupColors: Record<string, string> = {};

/** Set host-provided default colors for known group names (user overrides in localStorage always win). */
export const setDefaultGroupColors = (colors: Record<string, string>): void => {
    defaultGroupColors = { ...defaultGroupColors, ...colors };
};

export const getGroupColors = (): Record<string, string> => {
    try {
        const raw = localStorage.getItem(GROUP_COLORS_KEY);
        if (!raw) return {};
        const parsed = JSON.parse(raw);
        return parsed && typeof parsed === 'object' ? parsed : {};
    } catch {
        return {};
    }
};

export const setGroupColor = (group: string, palette: string | null): void => {
    const next = getGroupColors();
    if (!palette) {
        delete next[group];
    } else {
        next[group] = palette;
    }
    try {
        localStorage.setItem(GROUP_COLORS_KEY, JSON.stringify(next));
    } catch {
        // ignore storage errors
    }
    if (typeof window !== 'undefined') {
        window.dispatchEvent(new Event(GROUP_COLORS_EVENT));
    }
};

/** Re-render component whenever user tweaks group badge colors. */
export const useGroupColors = (): Record<string, string> => {
    const [colors, setColors] = useState<Record<string, string>>(getGroupColors);
    useEffect(() => {
        if (typeof window === 'undefined') return;
        const onChange = () => setColors(getGroupColors());
        window.addEventListener(GROUP_COLORS_EVENT, onChange);
        window.addEventListener('storage', onChange);
        return () => {
            window.removeEventListener(GROUP_COLORS_EVENT, onChange);
            window.removeEventListener('storage', onChange);
        };
    }, []);
    return colors;
};

/** Chakra color palette for a group name: user override > host default > deterministic hash. */
export const groupColorPalette = (group: string, overrides?: Record<string, string>): string => {
    const map = overrides ?? getGroupColors();
    if (map[group]) return map[group];
    if (defaultGroupColors[group]) return defaultGroupColors[group];
    let h = 2166136261;
    for (let i = 0; i < group.length; i++) {
        h ^= group.charCodeAt(i);
        h = Math.imul(h, 16777619);
    }
    return GROUP_PALETTES[(h >>> 0) % (GROUP_PALETTES.length - 1)];
};
