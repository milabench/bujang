import React, { useEffect, useId, useMemo, useState } from 'react';
import { Box, Text } from '@chakra-ui/react';
import type { PipelineNode } from '../types';
import { useColorMode } from '../hooks/useColorMode';

/** A job of the graph: its step label (the same as the server's, `0.prepare`, `1.runs/0.a`) and what it waits on */
export interface GraphStep {
    id: string;
    step: string;
    script: string;
    profile: string;
    /** what the step sets (its "env"): tells apart the steps of one script */
    env?: Record<string, string>;
    after: string[];
    /** the sweep variable of its parallel group (nearest one) and its value: what tells it apart from its siblings */
    sweepKey?: string;
    sweep?: string;
}

/**
 * The sweep variable of a parallel group: its `sweep`, else the env variable every job of the group sets,
 * each to another value (the first one in the order of the first job; the server guesses the same way)
 */
export const groupSweepKey = (group: PipelineNode): string | undefined => {
    if (group.type !== 'parallel') return undefined;
    if (group.sweep) return group.sweep;
    const jobs = group.jobs.filter((child) => child.type === 'job');
    if (jobs.length < 2 || jobs.length !== group.jobs.length) return undefined;
    const envs = jobs.map((job) => (job.type === 'job' && job.env) || {});
    return Object.keys(envs[0]).find((key) => {
        const values = envs.map((env) => env[key]);
        return values.every(Boolean) && new Set(values).size === values.length;
    });
};

/** The value of the sweep variable `key` for a job, undefined when the job does not set it */
export const sweepValue = (env: Record<string, string> | undefined, key: string | undefined): string | undefined =>
    key && env && env[key] !== undefined && env[key] !== '' ? env[key] : undefined;

// Pipeline.step_links on the server: "<index>.<script stem or group name>", unsafe characters as _
const label = (node: PipelineNode, index: number): string => {
    const name = node.type === 'job'
        ? (node.script.split('/').pop() || node.script).replace(/\.[^.]*$/, '')
        : node.name;
    return `${index}.${(name || 'step').replace(/[^A-Za-z0-9._-]/g, '_')}`;
};

interface Group {
    id: string;
    kind: 'sequential' | 'parallel';
    name: string;
    steps: string[];
    groups: Group[];
}

/**
 * The steps of a definition with their dependencies (sequential: each child waits on the one before;
 * parallel: the children share the dependencies, the next node waits on all of them).
 */
export function pipelineSteps(root: PipelineNode): { steps: GraphStep[]; root: Group | null } {
    const steps: GraphStep[] = [];
    let counter = 0;

    const walk = (node: PipelineNode, path: string[], deps: string[], group: Group | null, sweepKey?: string): string[] => {
        if (node.type === 'job') {
            const id = `s${counter++}`;
            const sweep = sweepValue(node.env, sweepKey);
            steps.push({
                id, step: path.join('/'), script: node.script, profile: node.profile, env: node.env, after: deps,
                ...(sweep ? { sweepKey, sweep } : {}),
            });
            group?.steps.push(id);
            return [id];
        }
        const sub: Group = { id: `g${counter++}`, kind: node.type, name: node.name, steps: [], groups: [] };
        group?.groups.push(sub);
        const children = node.jobs || [];
        if (node.type === 'sequential') {
            let current = deps;
            children.forEach((child, i) => { current = walk(child, [...path, label(child, i)], current, sub, sweepKey); });
            return current;
        }
        const key = groupSweepKey(node) || sweepKey;
        if (children.length === 0) return deps;
        return children.flatMap((child, i) => walk(child, [...path, label(child, i)], deps, sub, key));
    };

    if (root.type === 'job') {
        walk(root, [label(root, 0)], [], null);
        return { steps, root: null };
    }
    const top: Group = { id: 'root', kind: root.type, name: root.name, steps: [], groups: [] };
    // the root group is the pipeline itself: no box around it
    const children = root.jobs || [];
    if (root.type === 'sequential') {
        let current: string[] = [];
        children.forEach((child, i) => { current = walk(child, [label(child, i)], current, top); });
    } else {
        children.forEach((child, i) => walk(child, [label(child, i)], [], top, groupSweepKey(root)));
    }
    return { steps, root: top };
}

/** Above this many steps the mermaid graph is unreadable: it is not drawn */
export const MAX_GRAPH_STEPS = 10;

/** Whether the graph of `root` is small enough to draw (at most MAX_GRAPH_STEPS steps) */
export const graphIsDrawable = (root: PipelineNode): boolean => pipelineSteps(root).steps.length <= MAX_GRAPH_STEPS;

const STATE_CLASS:Record<string, string> = {
    COMPLETED: 'done',
    RUNNING: 'running', COMPLETING: 'running', CONFIGURING: 'running',
    PENDING: 'waiting', HELD: 'waiting', STARTING: 'waiting', SUBMITTED: 'waiting', REQUEUED: 'waiting',
    FAILED: 'failed', DEPENDENCY_FAILED: 'failed', LOST: 'failed', TIMEOUT: 'failed', OUT_OF_MEMORY: 'failed',
    NODE_FAIL: 'failed', BOOT_FAIL: 'failed', DEADLINE: 'failed', PREEMPTED: 'failed',
    CANCELLED: 'cancelled',
};

const escape = (text: string) => text.replace(/["<>]/g, (c) => ({ '"': '#quot;', '<': '#lt;', '>': '#gt;' })[c] as string);

/** Mermaid flowchart of a pipeline; `states`: step label -> state, colours the steps of a run */
export function pipelineMermaid(root: PipelineNode, states: Record<string, string> = {}, dark = false): string {
    const { steps, root: top } = pipelineSteps(root);
    const byId = new Map(steps.map((s) => [s.id, s]));
    const lines = ['flowchart LR'];

    const node = (id: string, indent: string) => {
        const s = byId.get(id)!;
        const state = states[s.step];
        // under a sweep: the swept value names the step, the rest of its env stays below
        const env = Object.entries(s.env ?? {}).filter(([k]) => k !== s.sweepKey).map(([k, v]) => `${k}=${v}`).join(' ');
        const parts = [s.sweep ?? s.script, s.profile, env.length > 60 ? `${env.slice(0, 57)}...` : env, state].filter(Boolean) as string[];
        lines.push(`${indent}${id}["${parts.map(escape).join('<br/>')}"]`);
    };
    const group = (g: Group, indent: string, boxed: boolean) => {
        if (boxed) lines.push(`${indent}subgraph ${g.id}["${escape(g.name)} · ${g.kind}"]`);
        const inner = boxed ? `${indent}  ` : indent;
        g.steps.forEach((id) => node(id, inner));
        g.groups.forEach((sub) => group(sub, inner, true));
        if (boxed) lines.push(`${indent}end`);
    };
    if (top) group(top, '  ', false);
    else steps.forEach((s) => node(s.id, '  '));

    for (const s of steps) for (const dep of s.after) lines.push(`  ${dep} --> ${s.id}`);

    const palette = dark
        ? { done: '#22543d,#68d391', running: '#2a4365,#63b3ed', waiting: '#5f370e,#f6ad55', failed: '#63171b,#fc8181', cancelled: '#2d3748,#a0aec0' }
        : { done: '#c6f6d5,#38a169', running: '#bee3f8,#3182ce', waiting: '#feebc8,#dd6b20', failed: '#fed7d7,#e53e3e', cancelled: '#edf2f7,#718096' };
    for (const [name, colors] of Object.entries(palette)) {
        const [fill, stroke] = colors.split(',');
        lines.push(`  classDef ${name} fill:${fill},stroke:${stroke},stroke-width:2px`);
    }
    for (const s of steps) {
        const cls = states[s.step] ? STATE_CLASS[states[s.step]] : undefined;
        if (cls) lines.push(`  class ${s.id} ${cls}`);
    }
    return lines.join('\n');
}

let mermaidCounter = 0;

/**
 * Run `fn` with the global AMD `define` hidden.
 *
 * @monaco-editor/react loads Monaco's AMD loader (vs/loader.js), which installs `window.define`.
 * Mermaid bundles fastdom / fastdom-promised, whose UMD wrappers test `typeof define` before
 * `module` and so call an anonymous `define(...)` when it exists. Monaco's loader then throws
 * "Can only have one anonymous define call per script file". It happens only after an editor
 * was opened. Hiding `define` makes them take the CommonJS branch the bundler wrapped them in.
 * Mermaid loads its diagram chunks lazily during render, so render goes inside too.
 */
let amdHidden = 0;
let savedDefine: unknown;
async function withoutAmdDefine<T>(fn: () => Promise<T>): Promise<T> {
    const w = window as unknown as { define?: unknown };
    if (amdHidden++ === 0) {
        savedDefine = w.define;
        w.define = undefined;
    }
    try {
        return await fn();
    } finally {
        if (--amdHidden === 0 && savedDefine !== undefined) {
            w.define = savedDefine;
            savedDefine = undefined;
        }
    }
}

/** The pipeline graph, rendered by mermaid (loaded on first use) */
export const PipelineGraph: React.FC<{ definition: PipelineNode; states?: Record<string, string> }> = ({ definition, states }) => {
    const { colorMode } = useColorMode();
    const dark = colorMode === 'dark';
    const source = useMemo(() => pipelineMermaid(definition, states, dark), [definition, states, dark]);
    const baseId = useId().replace(/[^A-Za-z0-9]/g, '');
    const [svg, setSvg] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        let cancelled = false;
        (async () => {
            try {
                const { svg: out } = await withoutAmdDefine(async () => {
                    const mermaid = (await import('mermaid')).default;
                    mermaid.initialize({ startOnLoad: false, theme: dark ? 'dark' : 'default', securityLevel: 'strict', flowchart: { htmlLabels: true } });
                    return mermaid.render(`bujang-pipeline-${baseId}-${mermaidCounter++}`, source);
                });
                if (!cancelled) { setSvg(out); setError(null); }
            } catch (e) {
                if (!cancelled) setError((e as Error).message || String(e));
            }
        })();
        return () => { cancelled = true; };
    }, [source, dark, baseId]);

    if (error) {
        return (
            <Box>
                <Text color="red.500" fontSize="sm">Cannot draw the pipeline: {error}</Text>
                <Box as="pre" fontSize="xs" mt={2} color="var(--color-text-muted)">{source}</Box>
            </Box>
        );
    }
    if (!svg) return <Text color="var(--color-text-muted)" fontSize="sm">Drawing the pipeline...</Text>;
    return <Box overflowX="auto" css={{ '& svg': { maxWidth: '100%', height: 'auto' } }} dangerouslySetInnerHTML={{ __html: svg }} />;
};
