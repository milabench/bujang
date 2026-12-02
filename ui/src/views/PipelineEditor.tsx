import React, { useEffect, useMemo, useState } from 'react';
import {
    Badge,
    Box,
    Button,
    Code,
    Dialog,
    Field,
    Flex,
    HStack,
    IconButton,
    Input,
    NativeSelect,
    Tabs,
    Text,
    Textarea,
    VStack,
} from '@chakra-ui/react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuPlus, LuTrash2 } from 'react-icons/lu';
import { getSlurmTemplateContent, saveSlurmProfile, saveSlurmTemplate } from '../api';
import type { ApiError, PipelineNode, PipelineTemplatePayload, SlurmProfile } from '../types';
import { MonacoEditor } from '../components/MonacoEditor';
import { toaster } from '../toast';
import { groupSweepKey, sweepValue } from './PipelineGraph';

/**
 * A pipeline file (`{ type: 'pipeline', name, description, definition, job_id }`); the older
 * `pipelineName` / `rootNode` fields are read for template files written before the server format.
 */
export interface PipelineTemplateFileData {
    type?: string;
    name?: string;
    description?: string;
    definition?: PipelineNode;
    job_id?: string | null;
    pipelineName?: string;
    rootNode?: unknown;
}

// Profile names repeat between clusters and between the node types of a cluster (1-gpu, 4-gpu, ...):
// jobs reference "<cluster>/<node>/<name>" ("<cluster>/<name>" for profiles without a node type)
export const profileKey = (profile?: SlurmProfile): string => {
    if (!profile) return '';
    const cluster = profile.cluster || 'mila';
    return profile.node ? `${cluster}/${profile.node}/${profile.name}` : `${cluster}/${profile.name}`;
};

// A shorter key ("example-cpu", "<cluster>/<name>") is the first matching profile (the backend does the same)
const findProfile = (value: string | undefined, profiles: SlurmProfile[]): SlurmProfile | undefined => {
    if (!value) return undefined;
    const parts = value.split('/');
    const name = parts[parts.length - 1];
    const cluster = parts.length > 1 ? parts[0] : undefined;
    const node = parts.length > 2 ? parts[1] : undefined;
    return profiles.find((p) =>
        p.name === name
        && (cluster === undefined || (p.cluster || 'mila') === cluster)
        && (node === undefined || p.node === node));
};

export const profileLabel = (p: SlurmProfile) =>
    `${p.cluster || 'mila'} / ${p.name}${p.node ? ` (${p.node})` : ''}${p.executor === 'ssh' ? ' - ssh' : ''}`;

type Path = number[];
type NodeType = PipelineNode['type'];

const samePath = (a: Path | null, b: Path) => !!a && a.length === b.length && a.every((v, i) => v === b[i]);

const nodeAt = (root: PipelineNode, path: Path): PipelineNode | undefined => {
    let node: PipelineNode | undefined = root;
    for (const i of path) node = node && node.type !== 'job' ? node.jobs[i] : undefined;
    return node;
};

/** `root` with the node at `path` replaced by fn(node) (null removes it) */
const updateAt = (root: PipelineNode, path: Path, fn: (node: PipelineNode) => PipelineNode | null): PipelineNode => {
    if (path.length === 0) return fn(root) ?? root;
    if (root.type === 'job') return root;
    const [head, ...rest] = path;
    const jobs = root.jobs.flatMap((child, i) => {
        if (i !== head) return [child];
        const next = rest.length ? updateAt(child, rest, fn) : fn(child);
        return next ? [next] : [];
    });
    return { ...root, jobs };
};

const scriptStem = (script: string) => (script.split('/').pop() || script).replace(/\.[^.]*$/, '');

const nodeName = (node: PipelineNode) => (node.type === 'job' ? (node.script ? scriptStem(node.script) : '') : node.name);

/** What is missing before saving, null when the pipeline can be saved */
const problem = (node: PipelineNode): string | null => {
    if (node.type === 'job') {
        if (!node.script) return 'a job has no script';
        if (!node.profile) return `${scriptStem(node.script)} has no resources`;
        return null;
    }
    if (!node.name.trim()) return `a ${node.type} group has no name`;
    for (const child of node.jobs) {
        const p = problem(child);
        if (p) return p;
    }
    return null;
};

const changeType = (node: PipelineNode, type: NodeType, fallback: { script: string; profile: string }): PipelineNode => {
    if (type === node.type) return node;
    if (type === 'job') {
        // a group becomes its first job (or a new one)
        const first = node.type !== 'job' ? node.jobs.find((j) => j.type === 'job') : undefined;
        return first ?? { type: 'job', script: fallback.script, profile: fallback.profile };
    }
    if (node.type === 'job') return { type, name: scriptStem(node.script) || type, jobs: [node] };
    return { ...node, type };
};

/** The `export NAME=CONSTANT` lines of a script, read as the server does to resolve the labels (script_arguments) */
const exportedConstants = (script: string): Record<string, string> => {
    const out: Record<string, string> = {};
    for (const [, name, raw] of script.matchAll(/^[ \t]*export[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*([^$\n\r]*?)[ \t]*\r?$/gm)) {
        const value = raw.trim();
        const quoted = value.length >= 2 && value[0] === value[value.length - 1] && `"'`.includes(value[0]);
        out[name] = quoted ? value.slice(1, -1) : value;
    }
    return out;
};

/** The label a job will get (resolve_label of the server): its own, its nearest group's or its script's, `{NAME}` filled */
const resolvedLabel = (job: Extract<PipelineNode, { type: 'job' }>, inherited: string | undefined, script: string | undefined): string => {
    const values: Record<string, string> = { ...exportedConstants(script ?? ''), ...(job.env ?? {}) };
    const template = job.label || inherited || values.BUJANG_JOB_LABEL || values.JR_JOB_LABEL || '';
    return template.replace(/\{([A-Za-z_][A-Za-z0-9_]*)\}/g, (all, name: string) => String(values[name] ?? all)).split(/\s+/).filter(Boolean).join(' ').slice(0, 200);
};

/** The scripts of the jobs under a node */
const scriptsOf = (node: PipelineNode): string[] => (node.type === 'job' ? (node.script ? [node.script] : []) : node.jobs.flatMap(scriptsOf));

const TYPE_LABEL: Record<NodeType, string> = { job: 'Job', sequential: 'Sequential', parallel: 'Parallel' };
export const TYPE_COLOR: Record<NodeType, string> = {
    job: 'var(--color-pipeline-job-border)',
    sequential: 'var(--color-pipeline-seq-border)',
    parallel: 'var(--color-pipeline-par-border)',
};
const INDENT = 12;

/** What the pointer is on: a node (row) or its delete button; the rows of its subtree are tinted */
type Hover = { path: Path; mode: 'row' | 'delete' } | null;
const isWithin = (path: Path, root: Path) => root.length <= path.length && root.every((v, i) => v === path[i]);
const DELETE_TINT = 'rgba(229, 62, 62, 0.16)';
const GROUP_TINT = 'rgba(49, 130, 206, 0.08)';

/** The tint of a row of the subtree at `path`: red when it is about to be deleted, light for a hovered group */
const hoverTint = (hover: Hover, path: Path, root: PipelineNode): string | undefined => {
    if (!hover || !isWithin(path, hover.path)) return undefined;
    if (hover.mode === 'delete') return DELETE_TINT;
    return nodeAt(root, hover.path)?.type !== 'job' ? GROUP_TINT : undefined;
};

const TypeSelect: React.FC<{ value: NodeType; onChange: (t: NodeType) => void }> = ({ value, onChange }) => (
    <NativeSelect.Root size="xs" w="100px" flexShrink={0} onClick={(e) => e.stopPropagation()}>
        <NativeSelect.Field
            value={value}
            onChange={(e) => onChange(e.target.value as NodeType)}
            borderColor={TYPE_COLOR[value]}
            fontWeight="semibold"
            fontSize="11px"
            h="22px"
            ps={1.5}
            pe={5}
            aria-label="Node type"
        >
            <option value="job">{TYPE_LABEL.job}</option>
            <option value="sequential">{TYPE_LABEL.sequential}</option>
            <option value="parallel">{TYPE_LABEL.parallel}</option>
        </NativeSelect.Field>
        <NativeSelect.Indicator boxSize="3" />
    </NativeSelect.Root>
);

/** One node of the tree and, for a group, its children then a dummy row that adds a step at the end */
const TreeRows: React.FC<{
    node: PipelineNode;
    path: Path;
    /** "1." for the steps of a sequential group, a dot for those of a parallel one */
    marker?: string;
    selected: Path | null;
    onSelect: (path: Path) => void;
    onType: (path: Path, type: NodeType) => void;
    onDelete: (path: Path) => void;
    onAdd: (path: Path) => void;
    root: PipelineNode;
    hover: Hover;
    onHover: (hover: Hover) => void;
    /** the sweep variable of the nearest parallel group above: its value names a job */
    sweepKey?: string;
    /** the label of the nearest group above that has one */
    groupLabel?: string;
    /** the content of the scripts, to resolve the labels */
    scripts: Record<string, string | undefined>;
}> = ({ node, path, marker, selected, onSelect, onType, onDelete, onAdd, root, hover, onHover, sweepKey, groupLabel, scripts }) => {
    const depth = path.length;
    const isSelected = samePath(selected, path);
    const swept = node.type === 'job' ? sweepValue(node.env, sweepKey) : undefined;
    const name = swept ?? nodeName(node);
    const childSweep = groupSweepKey(node) || sweepKey;
    const label = node.type === 'job' ? resolvedLabel(node, groupLabel, scripts[node.script]) : '';
    const tint = hoverTint(hover, path, root);
    const deleting = hover?.mode === 'delete' && !!tint;
    return (
        <>
            <HStack
                gap={2}
                h="30px"
                pl={`${depth * INDENT + 2}px`}
                pr={1}
                cursor="pointer"
                bg={tint ?? (isSelected ? 'var(--color-bg-hover)' : undefined)}
                borderLeft="3px solid"
                borderLeftColor={isSelected ? 'var(--color-primary)' : 'transparent'}
                _hover={tint ? undefined : { bg: 'var(--color-bg-hover)' }}
                onMouseEnter={() => onHover({ path, mode: 'row' })}
                onClick={() => onSelect(path)}
                role="treeitem"
                aria-selected={isSelected}
            >
                {marker !== undefined && (
                    <Text w="16px" flexShrink={0} whiteSpace="nowrap" textAlign="right" fontSize="xs" fontFamily="mono" color="var(--color-text-muted)">
                        {marker}
                    </Text>
                )}
                <TypeSelect value={node.type} onChange={(t) => onType(path, t)} />
                <Text
                    flex={1}
                    minW={0}
                    truncate
                    fontSize="sm"
                    color={name ? 'var(--color-text)' : 'var(--color-text-muted)'}
                    textDecoration={deleting ? 'line-through' : undefined}
                >
                    {name || 'no script'}
                    {swept && node.type === 'job' && node.script && (
                        <Text as="span" color="var(--color-text-muted)"> · {scriptStem(node.script)}</Text>
                    )}
                    {label && <Text as="span" color="var(--color-text-muted)" title={label}> · {label}</Text>}
                </Text>
                {depth > 0 && (
                    <IconButton
                        aria-label="Remove"
                        title="Remove"
                        size="2xs"
                        variant="ghost"
                        color="var(--color-text-muted)"
                        _hover={{ color: 'red.500', bg: 'transparent' }}
                        onMouseEnter={() => onHover({ path, mode: 'delete' })}
                        onMouseLeave={() => onHover({ path, mode: 'row' })}
                        onClick={(e) => { e.stopPropagation(); onHover(null); onDelete(path); }}
                    >
                        <LuTrash2 />
                    </IconButton>
                )}
            </HStack>
            {node.type !== 'job' && (
                <>
                    {node.jobs.map((child, i) => (
                        <TreeRows
                            key={i}
                            node={child}
                            path={[...path, i]}
                            marker={node.type === 'sequential' ? `${i + 1}.` : '•'}
                            selected={selected}
                            onSelect={onSelect}
                            onType={onType}
                            onDelete={onDelete}
                            onAdd={onAdd}
                            root={root}
                            hover={hover}
                            onHover={onHover}
                            sweepKey={childSweep}
                            groupLabel={node.label || groupLabel}
                            scripts={scripts}
                        />
                    ))}
                    <Box
                        h="28px"
                        pl={`${(depth + 1) * INDENT + 2 + 3 + 16 + 8}px`}
                        display="flex"
                        alignItems="center"
                        bg={tint}
                        // the [+] adds to this group: show which one
                        onMouseEnter={() => onHover({ path, mode: 'row' })}
                    >
                        <IconButton
                            aria-label={`Add a step to ${node.name || node.type}`}
                            title={`Add a step to ${node.name || node.type}`}
                            size="2xs"
                            variant="outline"
                            borderStyle="dashed"
                            borderColor="var(--color-border)"
                            color="var(--color-text-muted)"
                            _hover={{ color: 'var(--color-primary)', borderColor: 'var(--color-primary)' }}
                            onClick={() => onAdd(path)}
                        >
                            <LuPlus />
                        </IconButton>
                    </Box>
                </>
            )}
        </>
    );
};

const PaneLabel: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Text fontSize="xs" fontWeight="semibold" textTransform="uppercase" letterSpacing="wide" color="var(--color-text-muted)">{children}</Text>
);

/** The arguments of a script: the `export NAME=value` lines of its `# ---- Arguments` section (with the
 * comment above each), the same as the job submission form and the server read */
interface ScriptArgument { name: string; value: string; comment: string }

const scriptArguments = (script: string): ScriptArgument[] => {
    const lines = script.split('\n');
    const begin = lines.findIndex((l) => /^#\s*-+\s*Arguments\s*$/.test(l));
    if (begin < 0) return [];
    const out: ScriptArgument[] = [];
    for (let i = begin + 1; i < lines.length; i++) {
        const line = lines[i];
        if (line.startsWith('# {START}')) break;
        const m = /^export\s+([A-Za-z_][A-Za-z0-9_]*)=(.*)$/.exec(line);
        if (!m || m[2].includes('$')) continue;
        let value = m[2].trim();
        if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) value = value.slice(1, -1);
        const above = lines[i - 1] ?? '';
        out.push({ name: m[1], value, comment: above.startsWith('# ') && !/^#\s*-+/.test(above) ? above.slice(2) : '' });
    }
    return out;
};

type JobNode = Extract<PipelineNode, { type: 'job' }>;

/** Values of this step: the script's arguments (default as placeholder) and other variables, kept in its "env" */
const ArgumentsTab: React.FC<{ job: JobNode; content?: string; onChange: (job: JobNode) => void }> = ({ job, content, onChange }) => {
    const args = useMemo(() => scriptArguments(content ?? ''), [content]);
    const env = job.env ?? {};
    const others = Object.keys(env).filter((k) => !args.some((a) => a.name === k));
    const [newName, setNewName] = useState('');

    const set = (name: string, value: string | null) => {
        const next = { ...env };
        if (value === null) delete next[name];
        else next[name] = value;
        const { env: _old, ...rest } = job;
        void _old;
        onChange(Object.keys(next).length ? { ...rest, env: next } : rest);
    };

    return (
        <VStack align="stretch" gap={3}>
            <Text fontSize="xs" color="var(--color-text-muted)">
                For this step only (saved in the pipeline, as its env). Empty: the value of the script.
            </Text>
            {content === undefined && <Text fontSize="sm" color="var(--color-text-muted)">Loading the script...</Text>}
            {content !== undefined && args.length === 0 && (
                <Text fontSize="sm" color="var(--color-text-muted)">The script has no `# ---- Arguments` section.</Text>
            )}
            {args.map((a) => (
                <Box key={a.name}>
                    <HStack gap={2}>
                        <Text w="150px" flexShrink={0} fontFamily="mono" fontSize="sm" color="var(--color-text)" truncate title={a.name}>{a.name}</Text>
                        <Input
                            size="sm"
                            fontFamily="mono"
                            value={env[a.name] ?? ''}
                            placeholder={a.value}
                            onChange={(e) => set(a.name, e.target.value === '' ? null : e.target.value)}
                            borderColor={env[a.name] !== undefined ? 'var(--color-primary)' : undefined}
                        />
                    </HStack>
                    {a.comment && <Text fontSize="xs" color="var(--color-text-muted)" pl="158px" mt={0.5}>{a.comment}</Text>}
                </Box>
            ))}
            {others.length > 0 && <PaneLabel>Other variables (exported before the script)</PaneLabel>}
            {others.map((name) => (
                <HStack key={name} gap={2}>
                    <Text w="150px" flexShrink={0} fontFamily="mono" fontSize="sm" color="var(--color-text)" truncate title={name}>{name}</Text>
                    <Input size="sm" fontFamily="mono" value={env[name]} onChange={(e) => set(name, e.target.value)} />
                    <IconButton aria-label={`Remove ${name}`} size="xs" variant="ghost" color="var(--color-text-muted)" onClick={() => set(name, null)}>
                        <LuTrash2 />
                    </IconButton>
                </HStack>
            ))}
            <HStack gap={2}>
                <Input
                    size="sm"
                    w="150px"
                    fontFamily="mono"
                    placeholder="NEW_VARIABLE"
                    value={newName}
                    onChange={(e) => setNewName(e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, ''))}
                />
                <Button
                    size="xs"
                    variant="outline"
                    disabled={!/^[A-Z_][A-Z0-9_]*$/.test(newName) || newName in env}
                    onClick={() => { set(newName, ''); setNewName(''); }}
                >
                    <LuPlus /> Variable
                </Button>
            </HStack>
        </VStack>
    );
};

/** The profile of the step: its sbatch arguments, saved in the user's profiles file (shared by every job using it) */
const ResourcesTab: React.FC<{ job: JobNode; profile?: SlurmProfile; onChange: (job: JobNode) => void }> = ({ job, profile, onChange }) => {
    const queryClient = useQueryClient();
    const [args, setArgs] = useState((profile?.sbatch_args ?? []).join('\n'));
    const [name, setName] = useState(profile?.node ? `${profile.name}-custom` : profile?.name ?? '');
    useEffect(() => {
        // eslint-disable-next-line react-hooks/set-state-in-effect -- another profile picked: start from it
        setArgs((profile?.sbatch_args ?? []).join('\n'));
        setName(profile?.node ? `${profile.name}-custom` : profile?.name ?? '');
    }, [profile]);

    const save = useMutation({
        mutationFn: saveSlurmProfile,
        onSuccess: async (_, request) => {
            await queryClient.invalidateQueries({ queryKey: ['slurm-profiles'] });
            if (!profile || request.name !== profile.name) onChange({ ...job, profile: `${request.cluster}/${request.name}` });
            toaster.create({ title: `Profile ${request.name} saved`, type: 'success', duration: 3000 });
        },
        onError: (error: ApiError) => toaster.create({ title: 'Failed to save the profile', description: error.message, type: 'error' }),
    });

    if (!profile) return <Text fontSize="sm" color="var(--color-text-muted)">Pick resources first.</Text>;
    const lines = args.split('\n').map((l) => l.trim()).filter(Boolean);
    const unchanged = name === profile.name && lines.join('\n') === profile.sbatch_args.join('\n');
    const nodeProfile = !!profile.node && name === profile.name;

    return (
        <VStack align="stretch" gap={3}>
            <Text fontSize="xs" color="var(--color-text-muted)">
                Shared: every job and pipeline using {profile.cluster || 'mila'}/{profile.name} gets these. Save under a
                new name to change this step only.
            </Text>
            {profile.description && <Text fontSize="sm" color="var(--color-text-muted)">{profile.description}</Text>}
            <Field.Root>
                <Field.Label fontSize="xs">sbatch arguments, one per line</Field.Label>
                <Textarea size="sm" fontFamily="mono" rows={Math.max(4, lines.length + 1)} value={args} onChange={(e) => setArgs(e.target.value)} />
            </Field.Root>
            <HStack gap={2} align="flex-end">
                <Field.Root w="220px" invalid={nodeProfile}>
                    <Field.Label fontSize="xs">Profile name ({profile.cluster || 'mila'})</Field.Label>
                    <Input size="sm" value={name} onChange={(e) => setName(e.target.value.trim())} />
                </Field.Root>
                <Button
                    size="sm"
                    variant="outline"
                    disabled={!name || unchanged || nodeProfile || lines.length === 0}
                    loading={save.isPending}
                    onClick={() => save.mutate({ name, cluster: profile.cluster || 'mila', sbatch_args: lines })}
                >
                    {name === profile.name ? 'Save profile' : 'Save as new profile'}
                </Button>
            </HStack>
            {nodeProfile && (
                <Text fontSize="xs" color="var(--color-text-muted)">
                    {profile.name} comes from the node types of {profile.cluster}: save it under another name.
                </Text>
            )}
        </VStack>
    );
};

/** The script file: shared by every step and pipeline using it */
const ScriptTab: React.FC<{ script: string; content?: string; usedBy: number }> = ({ script, content, usedBy }) => {
    const queryClient = useQueryClient();
    const [text, setText] = useState(content ?? '');
    useEffect(() => {
        // eslint-disable-next-line react-hooks/set-state-in-effect -- the file arrives after the tab opens, or another script is picked
        setText(content ?? '');
    }, [content, script]);

    const save = useMutation({
        mutationFn: saveSlurmTemplate,
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['slurm-template-content', script] });
            toaster.create({ title: `${script} saved`, type: 'success', duration: 3000 });
        },
        onError: (error: ApiError) => toaster.create({ title: `Failed to save ${script}`, description: error.message, type: 'error' }),
    });

    if (content === undefined) return <Text fontSize="sm" color="var(--color-text-muted)">Loading {script}...</Text>;
    return (
        <Flex direction="column" gap={2} h="100%" minH={0}>
            <HStack gap={2}>
                <Text fontSize="xs" color="var(--color-text-muted)" flex={1}>
                    Shared file: {usedBy > 1 ? `${usedBy} steps of this pipeline use it` : 'this step uses it'}, other pipelines and jobs may too.
                </Text>
                {text !== content && <Button size="xs" variant="ghost" onClick={() => setText(content)}>Revert</Button>}
                <Button
                    size="xs"
                    variant="outline"
                    disabled={text === content}
                    loading={save.isPending}
                    onClick={() => save.mutate({ name: script, content: text })}
                >
                    Save script
                </Button>
            </HStack>
            <Box flex={1} minH="240px">
                <MonacoEditor value={text} onChange={setText} height="100%" />
            </Box>
        </Flex>
    );
};

/** `node` with this label, without any when it is empty */
const withLabel = <T extends PipelineNode, >(node: T, label: string): T => {
    const { label: _old, ...rest } = node;
    return (label ? { ...rest, label } : rest) as T;
};

/** The label of a job, or of the jobs under a group */
const LabelField: React.FC<{ value?: string; help: string; onChange: (label: string) => void }> = ({ value, help, onChange }) => (
    <Field.Root>
        <Field.Label fontSize="xs">Label (optional)</Field.Label>
        <Input size="sm" placeholder="train lr={LR}" value={value ?? ''} onChange={(e) => onChange(e.target.value)} />
        <Field.HelperText fontSize="xs">{help}</Field.HelperText>
    </Field.Root>
);

/** The selected job: script and resources pickers, then its arguments, its profile and its script */
const JobPane: React.FC<{
    job: JobNode;
    profiles: SlurmProfile[];
    templates: string[];
    usedBy: number;
    onChange: (job: JobNode) => void;
}> = ({ job, profiles, templates, usedBy, onChange }) => {
    const profile = findProfile(job.profile, profiles);
    const selectedProfile = profile ? profileKey(profile) : job.profile;
    const scripts = templates.includes(job.script) || !job.script ? templates : [job.script, ...templates];
    const [tab, setTab] = useState('arguments');
    const { data: content } = useQuery({
        queryKey: ['slurm-template-content', job.script],
        queryFn: () => getSlurmTemplateContent(job.script),
        enabled: !!job.script,
        retry: false,
        staleTime: 30_000,
    });

    return (
        <Flex direction="column" gap={3} h="100%" minH={0}>
            <LabelField
                value={job.label}
                help="Names the job in the job list, {NAME} is the value of its argument NAME. Empty: the label of its group, else the script's BUJANG_JOB_LABEL."
                onChange={(label) => onChange(withLabel(job, label))}
            />
            <HStack gap={3} align="flex-end" flexWrap="wrap">
                <Field.Root flex="1 1 220px">
                    <Field.Label fontSize="xs">Script</Field.Label>
                    <NativeSelect.Root size="sm">
                        <NativeSelect.Field value={job.script} onChange={(e) => onChange({ ...job, script: e.target.value })}>
                            {!job.script && <option value="">pick a script</option>}
                            {scripts.map((s) => <option key={s} value={s}>{s}</option>)}
                        </NativeSelect.Field>
                        <NativeSelect.Indicator />
                    </NativeSelect.Root>
                </Field.Root>
                <Field.Root flex="1 1 220px">
                    <Field.Label fontSize="xs">Resources</Field.Label>
                    <NativeSelect.Root size="sm">
                        <NativeSelect.Field
                            value={selectedProfile}
                            // an unchanged profile keeps how the file wrote it ("example-cpu": the default cluster)
                            onChange={(e) => onChange({ ...job, profile: e.target.value })}
                        >
                            {!job.profile && <option value="">pick resources</option>}
                            {job.profile && !profile && <option value={job.profile}>{job.profile} (unknown)</option>}
                            {profiles.map((p) => <option key={profileKey(p)} value={profileKey(p)}>{profileLabel(p)}</option>)}
                        </NativeSelect.Field>
                        <NativeSelect.Indicator />
                    </NativeSelect.Root>
                </Field.Root>
            </HStack>
            {profile && profile.sbatch_args.length > 0 && (
                <HStack gap={1} flexWrap="wrap">
                    {profile.sbatch_args.map((arg) => <Code key={arg} size="sm">{arg}</Code>)}
                    {job.proxy !== undefined && <Badge size="sm" variant="outline">proxy: {String(job.proxy)}</Badge>}
                </HStack>
            )}

            <Tabs.Root value={tab} onValueChange={(e) => setTab(e.value)} size="sm" variant="line" display="flex" flexDirection="column" flex={1} minH={0}>
                <Tabs.List>
                    <Tabs.Trigger value="arguments">
                        Arguments{job.env && Object.keys(job.env).length ? ` (${Object.keys(job.env).length})` : ''}
                    </Tabs.Trigger>
                    <Tabs.Trigger value="resources">Resources</Tabs.Trigger>
                    <Tabs.Trigger value="script">Script</Tabs.Trigger>
                </Tabs.List>
                <Tabs.Content value="arguments" flex={1} minH={0} overflow="auto" pt={3}>
                    <ArgumentsTab job={job} content={job.script ? content : ''} onChange={onChange} />
                </Tabs.Content>
                <Tabs.Content value="resources" flex={1} minH={0} overflow="auto" pt={3}>
                    <ResourcesTab job={job} profile={profile} onChange={onChange} />
                </Tabs.Content>
                <Tabs.Content value="script" flex={1} minH={0} pt={3} display={tab === 'script' ? 'flex' : undefined} flexDirection="column">
                    {job.script
                        ? <ScriptTab key={job.script} script={job.script} content={content} usedBy={usedBy} />
                        : <Text fontSize="sm" color="var(--color-text-muted)">Pick a script first.</Text>}
                </Tabs.Content>
            </Tabs.Root>
        </Flex>
    );
};

const GroupPane: React.FC<{
    group: Exclude<PipelineNode, { type: 'job' }>;
    isRoot: boolean;
    onChange: (group: Exclude<PipelineNode, { type: 'job' }>) => void;
}> = ({ group, isRoot, onChange }) => (
    <VStack align="stretch" gap={4}>
        <Field.Root>
            <Field.Label fontSize="xs">{group.type === 'sequential' ? 'Sequential' : 'Parallel'} group name</Field.Label>
            <Input size="sm" value={group.name} onChange={(e) => onChange({ ...group, name: e.target.value })} />
        </Field.Root>
        <LabelField
            value={group.label}
            help="Names every job under the group in the job list, {NAME} is the value of the argument NAME of each job. The label of a job, or of a closer group, wins."
            onChange={(label) => onChange(withLabel(group, label))}
        />
        {group.type === 'parallel' && (
            <Field.Root>
                <Field.Label fontSize="xs">Sweep variable (optional)</Field.Label>
                <Input
                    size="sm"
                    fontFamily="mono"
                    placeholder="ARGS"
                    value={group.sweep ?? ''}
                    onChange={(e) => {
                        const sweep = e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, '');
                        const { sweep: _old, ...rest } = group;
                        onChange(sweep ? { ...rest, sweep } : rest);
                    }}
                />
                <Field.HelperText fontSize="xs">
                    The env variable that tells its steps apart: the steps are shown by its value instead of their script.
                    Empty: the variable every step sets to another value, if there is one{groupSweepKey(group) && !group.sweep ? ` (${groupSweepKey(group)})` : ''}.
                </Field.HelperText>
            </Field.Root>
        )}
        <Text fontSize="sm" color="var(--color-text-muted)">
            {group.type === 'sequential'
                ? 'Its steps run one after the other: each waits for the previous one to succeed (afterok).'
                : 'Its steps start together, after what comes before the group. The step after the group waits for all of them.'}
            {isRoot ? ' This is the top of the pipeline.' : ''}
        </Text>
        <Text fontSize="sm" color="var(--color-text-muted)">
            {group.jobs.length} {group.jobs.length === 1 ? 'step' : 'steps'}: add one with the + row at its end, pick a row to edit it.
        </Text>
    </VStack>
);

const countScript = (node: PipelineNode, script: string): number =>
    node.type === 'job' ? Number(node.script === script) : node.jobs.reduce((n, c) => n + countScript(c, script), 0);

const EMPTY_ROOT: PipelineNode = { type: 'sequential', name: 'main', jobs: [] };

/** The pipeline editor: a compact tree on the left, the selected step on the right */
export const PipelineBuilder: React.FC<{
    isOpen: boolean;
    onClose: () => void;
    profiles: SlurmProfile[];
    templates: string[];
    loadedTemplateData?: PipelineTemplateFileData | null;
    onSaveTemplate: (data: PipelineTemplatePayload) => void;
}> = ({ isOpen, onClose, profiles, templates, loadedTemplateData, onSaveTemplate }) => {
    const [name, setName] = useState(loadedTemplateData?.name || loadedTemplateData?.pipelineName || '');
    const [description, setDescription] = useState(loadedTemplateData?.description || '');
    const [root, setRoot] = useState<PipelineNode>(loadedTemplateData?.definition ?? EMPTY_ROOT);
    const [selected, setSelected] = useState<Path | null>([]);
    const [hover, setHover] = useState<Hover>(null);

    // the dialog is mounted while open: start from the pipeline it opened with
    useEffect(() => {
        if (!loadedTemplateData) return;
        // eslint-disable-next-line react-hooks/set-state-in-effect -- the pipeline arrives after the first render when it is still loading
        setName(loadedTemplateData.name || loadedTemplateData.pipelineName || '');
        setDescription(loadedTemplateData.description || '');
        if (loadedTemplateData.definition) setRoot(loadedTemplateData.definition);
    }, [loadedTemplateData]);

    // the content of its scripts, to show the labels of its jobs
    const scriptNames = [...new Set(scriptsOf(root))];
    const contents = useQueries({
        queries: scriptNames.map((script) => ({
            queryKey: ['slurm-template-content', script],
            queryFn: () => getSlurmTemplateContent(script),
            retry: false,
            staleTime: 30_000,
        })),
    });
    const scripts = Object.fromEntries(scriptNames.map((script, i) => [script, contents[i]?.data]));

    const selectedNode = selected ? nodeAt(root, selected) : undefined;
    const issue = useMemo(() => problem(root), [root]);

    // a new job takes the resources of the job before it, else the first profile
    const fallbackFor = (group: PipelineNode) => {
        const jobs = group.type !== 'job' ? group.jobs.filter((j) => j.type === 'job') : [];
        const last = jobs[jobs.length - 1];
        return {
            script: templates[0] || '',
            profile: last && last.type === 'job' ? last.profile : profileKey(profiles[0]),
        };
    };

    const onAdd = (path: Path) => {
        const group = nodeAt(root, path);
        if (!group || group.type === 'job') return;
        const job: PipelineNode = { type: 'job', ...fallbackFor(group) };
        setRoot(updateAt(root, path, (g) => (g.type === 'job' ? g : { ...g, jobs: [...g.jobs, job] })));
        setSelected([...path, group.jobs.length]);
    };
    const onDelete = (path: Path) => {
        setRoot(updateAt(root, path, () => null));
        setSelected(path.slice(0, -1));
    };
    const onType = (path: Path, type: NodeType) => {
        const node = nodeAt(root, path);
        if (!node) return;
        if (type === 'job' && node.type !== 'job' && node.jobs.length > 1
            && !window.confirm(`Turn ${node.name} into a job? Its ${node.jobs.length} steps are removed, the first job is kept.`)) {
            return;
        }
        setRoot(updateAt(root, path, (n) => changeType(n, type, fallbackFor(n))));
        setSelected(path);
    };
    const replaceSelected = (node: PipelineNode) => {
        if (selected) setRoot(updateAt(root, selected, () => node));
    };

    const save = () => {
        if (!name || issue) return;
        onSaveTemplate({
            name,
            type: 'pipeline',
            ...(description.trim() ? { description: description.trim() } : {}),
            definition: root,
            job_id: null,
        });
        onClose();
    };

    return (
        <Dialog.Root open={isOpen} onOpenChange={(details) => { if (!details.open) onClose(); }} size="cover">
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content className="bujang-dialog" maxW="1100px" h="min(760px, 90vh)" display="flex" flexDirection="column">
                    <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                        <HStack gap={3} w="100%" pr={8} align="flex-start">
                            <Input
                                size="sm"
                                w="240px"
                                flexShrink={0}
                                value={name}
                                onChange={(e) => setName(e.target.value)}
                                placeholder="Pipeline name"
                                fontWeight="semibold"
                                aria-label="Pipeline name"
                            />
                            <Input
                                size="sm"
                                flex={1}
                                value={description}
                                onChange={(e) => setDescription(e.target.value)}
                                placeholder="Description: what it does, what to change before running it"
                                aria-label="Description"
                                title={description}
                            />
                        </HStack>
                        <Dialog.CloseTrigger />
                    </Dialog.Header>
                    <Dialog.Body p={0} flex={1} minH={0} display="flex">
                        <Box
                            w="360px"
                            flexShrink={0}
                            borderRight="1px solid"
                            borderColor="var(--color-border)"
                            overflowY="auto"
                            py={1}
                            onMouseLeave={() => setHover(null)}
                            role="tree"
                        >
                            <TreeRows
                                node={root}
                                path={[]}
                                selected={selected}
                                onSelect={setSelected}
                                onType={onType}
                                onDelete={onDelete}
                                onAdd={onAdd}
                                root={root}
                                hover={hover}
                                onHover={setHover}
                                scripts={scripts}
                            />
                        </Box>
                        <Box flex={1} minW={0} p={4} overflow="auto">
                            {selectedNode?.type === 'job' ? (
                                <JobPane
                                    key={selected?.join('.')}
                                    job={selectedNode}
                                    profiles={profiles}
                                    templates={templates}
                                    usedBy={countScript(root, selectedNode.script)}
                                    onChange={replaceSelected}
                                />
                            ) : selectedNode ? (
                                <GroupPane group={selectedNode} isRoot={selected?.length === 0} onChange={replaceSelected} />
                            ) : (
                                <Text color="var(--color-text-muted)" fontSize="sm">Pick a step on the left.</Text>
                            )}
                        </Box>
                    </Dialog.Body>
                    <Dialog.Footer py={3} px={4} borderTop="1px solid" borderColor="var(--color-border)">
                        {issue && <Text fontSize="sm" color="var(--color-text-muted)" mr="auto">Before saving: {issue}</Text>}
                        <Button variant="ghost" size="sm" onClick={onClose} color="var(--color-text)">Cancel</Button>
                        <Button
                            size="sm"
                            onClick={save}
                            disabled={!name || !!issue}
                            bg="var(--color-primary)"
                            color="var(--color-primary-text)"
                            _hover={{ bg: 'var(--color-primary-hover)' }}
                        >
                            Save Pipeline
                        </Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};
