import React, { useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
    Badge,
    Box,
    Button,
    Card,
    Flex,
    Heading,
    HStack,
    Input,
    Spinner,
    Text,
    VStack,
} from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuArrowLeft, LuLayoutDashboard, LuPencil, LuPlus, LuTrash2, LuX } from 'react-icons/lu';
import {
    deleteDashboard,
    getDashboard,
    getDashboards,
    getSlurmJobs,
    saveDashboard,
} from '../api';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';
import { toaster } from '../toast';
import type { CustomDashboard, SlurmJob } from '../types';
import { CollectionOverview, CollectionTabs, useCollectionTab } from './CollectionView';

function globToRegex(pattern: string): RegExp {
    const escaped = pattern.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.');
    return new RegExp(`^${escaped}$`, 'i');
}

function previewMatchJobs(allJobs: SlurmJob[], globSpec: string, manualIds: string[]): SlurmJob[] {
    const manual = new Set(manualIds);
    const parts = globSpec
        .split(',')
        .map((p) => p.trim())
        .filter(Boolean);
    const positive = parts.filter((p) => !p.startsWith('!')).map(globToRegex);
    const negative = parts
        .filter((p) => p.startsWith('!') && p.length > 1)
        .map((p) => globToRegex(p.slice(1)));

    return allJobs.filter((j) => {
        const jr = j.jr_job_id || '';
        if (!jr) return false;
        if (manual.has(jr)) return true;
        if (positive.length === 0 && negative.length === 0) return false;
        const extra = j as SlurmJob & { label?: string; groups?: string[] };
        const candidates = [jr, j.name || '', extra.label || '', ...(extra.groups || [])].filter(Boolean);
        const posOk = positive.length === 0 || positive.some((re) => candidates.some((c) => re.test(c)));
        const negOk = negative.every((re) => candidates.every((c) => !re.test(c)));
        return posOk && negOk;
    });
}

interface DashboardFormProps {
    initial?: Partial<CustomDashboard>;
    allJobs: SlurmJob[];
    saving: boolean;
    onCancel: () => void;
    onSubmit: (payload: { id?: string; name: string; description: string; glob: string; jobs: string[] }) => void;
}

const DashboardForm: React.FC<DashboardFormProps> = ({
    initial,
    allJobs,
    saving,
    onCancel,
    onSubmit,
}) => {
    const [name, setName] = useState(initial?.name ?? '');
    const [description, setDescription] = useState(initial?.description ?? '');
    const [glob, setGlob] = useState(initial?.glob ?? '');
    const [selectedJobs, setSelectedJobs] = useState<string[]>(initial?.jobs ?? []);
    const [jobSearch, setJobSearch] = useState('');

    const filteredPickerJobs = useMemo(() => {
        const q = jobSearch.trim().toLowerCase();
        const list = allJobs.filter((j) => !!j.jr_job_id);
        if (!q) return list.slice(0, 60);
        return list
            .filter((j) => {
                const extra = j as SlurmJob & { label?: string; groups?: string[] };
                return (
                    (j.jr_job_id || '').toLowerCase().includes(q) ||
                    (j.name || '').toLowerCase().includes(q) ||
                    (extra.label || '').toLowerCase().includes(q) ||
                    (extra.groups || []).some((g: string) => g.toLowerCase().includes(q))
                );
            })
            .slice(0, 60);
    }, [allJobs, jobSearch]);

    const matchedPreview = useMemo(
        () => previewMatchJobs(allJobs, glob, selectedJobs),
        [allJobs, glob, selectedJobs],
    );

    const toggleJob = (jrJobId: string) => {
        setSelectedJobs((prev) =>
            prev.includes(jrJobId) ? prev.filter((id) => id !== jrJobId) : [...prev, jrJobId],
        );
    };

    return (
        <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)">
            <Card.Body p={4}>
                <VStack align="stretch" gap={3}>
                    <Flex justify="space-between" align="center">
                        <Heading size="sm" color="var(--color-text)">
                            {initial?.id ? `Edit Dashboard: ${initial.name}` : 'Create Custom Dashboard'}
                        </Heading>
                        <Button size="xs" variant="ghost" onClick={onCancel}>
                            <LuX />
                        </Button>
                    </Flex>

                    <Flex gap={3} wrap="wrap">
                        <Box flex="1" minW="220px">
                            <Text fontSize="xs" mb={1} color="var(--color-text-muted)">
                                Dashboard Name *
                            </Text>
                            <Input
                                size="sm"
                                placeholder="e.g. DETR vs V7 Ablation"
                                value={name}
                                onChange={(e) => setName(e.target.value)}
                            />
                        </Box>
                        <Box flex="2" minW="260px">
                            <Text fontSize="xs" mb={1} color="var(--color-text-muted)">
                                Description (optional)
                            </Text>
                            <Input
                                size="sm"
                                placeholder="What this dashboard compares..."
                                value={description}
                                onChange={(e) => setDescription(e.target.value)}
                            />
                        </Box>
                    </Flex>

                    <Box>
                        <Text fontSize="xs" mb={1} color="var(--color-text-muted)">
                            Run Glob Pattern (comma-separated, matches job ID / name / label / group; prefix <code>!</code> to exclude)
                        </Text>
                        <Input
                            size="sm"
                            fontFamily="mono"
                            placeholder="e.g. detr_*, !*smoke*"
                            value={glob}
                            onChange={(e) => setGlob(e.target.value)}
                        />
                    </Box>

                    <Box>
                        <Flex justify="space-between" align="center" mb={1}>
                            <Text fontSize="xs" color="var(--color-text-muted)">
                                Manual Run List ({selectedJobs.length} pinned)
                            </Text>
                            {selectedJobs.length > 0 && (
                                <Button size="2xs" variant="ghost" onClick={() => setSelectedJobs([])}>
                                    Clear pinned
                                </Button>
                            )}
                        </Flex>

                        {selectedJobs.length > 0 && (
                            <Flex gap={1.5} wrap="wrap" mb={2}>
                                {selectedJobs.map((id) => (
                                    <Badge
                                        key={id}
                                        size="sm"
                                        colorPalette="blue"
                                        display="inline-flex"
                                        alignItems="center"
                                        gap={1}
                                        px={2}
                                        py={0.5}
                                    >
                                        <Text as="span" fontFamily="mono" fontSize="xs">
                                            {id}
                                        </Text>
                                        <button
                                            type="button"
                                            onClick={() => toggleJob(id)}
                                            style={{
                                                cursor: 'pointer',
                                                marginLeft: '2px',
                                                background: 'none',
                                                border: 'none',
                                                color: 'inherit',
                                                padding: 0,
                                                lineHeight: 1,
                                            }}
                                            title="Remove run"
                                        >
                                            ×
                                        </button>
                                    </Badge>
                                ))}
                            </Flex>
                        )}

                        <Input
                            size="xs"
                            mb={2}
                            placeholder="Filter runs to add/remove..."
                            value={jobSearch}
                            onChange={(e) => setJobSearch(e.target.value)}
                        />
                        <Box
                            maxH="180px"
                            overflowY="auto"
                            borderRadius="md"
                            border="1px solid var(--color-border)"
                            bg="var(--color-bg-page)"
                            p={1.5}
                        >
                            {filteredPickerJobs.length === 0 ? (
                                <Text fontSize="xs" p={2} color="var(--color-text-muted)">
                                    No matching runs.
                                </Text>
                            ) : (
                                <VStack align="stretch" gap={0.5}>
                                    {filteredPickerJobs.map((j) => {
                                        const jr = j.jr_job_id!;
                                        const checked = selectedJobs.includes(jr);
                                        return (
                                            <Flex
                                                key={jr}
                                                as="label"
                                                align="center"
                                                gap={2}
                                                px={2}
                                                py={1}
                                                borderRadius="sm"
                                                cursor="pointer"
                                                bg={checked ? 'var(--color-bg-subtle)' : 'transparent'}
                                                _hover={{ bg: 'var(--color-bg-hover)' }}
                                            >
                                                <input
                                                    type="checkbox"
                                                    checked={checked}
                                                    onChange={() => toggleJob(jr)}
                                                />
                                                <Text fontSize="xs" fontFamily="mono" color="var(--color-text)" truncate>
                                                    {jr}
                                                </Text>
                                                {j.name && j.name !== jr && (
                                                    <Text fontSize="xs" color="var(--color-text-muted)" truncate>
                                                        {j.name}
                                                    </Text>
                                                )}
                                                {j.job_state && (
                                                    <Badge size="xs" ml="auto" variant="subtle">
                                                        {j.job_state}
                                                    </Badge>
                                                )}
                                            </Flex>
                                        );
                                    })}
                                </VStack>
                            )}
                        </Box>
                    </Box>

                    <Flex justify="space-between" align="center" pt={1}>
                        <Text fontSize="xs" color="var(--color-text-muted)">
                            Matches <strong>{matchedPreview.length}</strong> run{matchedPreview.length === 1 ? '' : 's'}
                        </Text>
                        <HStack gap={2}>
                            <Button size="sm" variant="outline" onClick={onCancel}>
                                Cancel
                            </Button>
                            <Button
                                size="sm"
                                bg="var(--color-primary)"
                                color="var(--color-primary-text)"
                                disabled={!name.trim() || saving}
                                onClick={() =>
                                    onSubmit({
                                        id: initial?.id,
                                        name: name.trim(),
                                        description: description.trim(),
                                        glob: glob.trim(),
                                        jobs: selectedJobs,
                                    })
                                }
                            >
                                {saving ? 'Saving...' : initial?.id ? 'Save Changes' : 'Create Dashboard'}
                            </Button>
                        </HStack>
                    </Flex>
                </VStack>
            </Card.Body>
        </Card.Root>
    );
};

export const DashboardsView: React.FC = () => {
    usePageTitle('Dashboards');
    const paths = useBujangPaths();
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const [creating, setCreating] = useState(false);
    const [editingDash, setEditingDash] = useState<CustomDashboard | null>(null);

    const { data, isLoading, error } = useQuery({
        queryKey: ['bujang-dashboards'],
        queryFn: getDashboards,
    });

    const { data: allJobs = [] } = useQuery({
        queryKey: ['slurm-jobs'],
        queryFn: getSlurmJobs,
        enabled: creating || editingDash !== null,
        staleTime: 30_000,
    });

    const saveMut = useMutation({
        mutationFn: saveDashboard,
        onSuccess: (saved) => {
            queryClient.invalidateQueries({ queryKey: ['bujang-dashboards'] });
            queryClient.invalidateQueries({ queryKey: ['bujang-dashboard', saved.id] });
            setCreating(false);
            setEditingDash(null);
            toaster.create({ title: `Saved dashboard "${saved.name}"`, type: 'success', duration: 2500 });
            if (!editingDash) {
                navigate(paths.dashboardDetails(saved.id));
            }
        },
        onError: (err: unknown) => {
            toaster.create({ title: 'Failed to save dashboard', description: String(err), type: 'error', duration: 4000 });
        },
    });

    const deleteMut = useMutation({
        mutationFn: deleteDashboard,
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['bujang-dashboards'] });
            toaster.create({ title: 'Dashboard deleted', type: 'info', duration: 2500 });
        },
    });

    const dashboards = data?.dashboards ?? [];

    return (
        <Box p={6} h="100%" bg="var(--color-bg-page)" overflowY="auto">
            <VStack align="stretch" gap={5}>
                <Flex justify="space-between" align="center" wrap="wrap" gap={3}>
                    <Box>
                        <Heading size="xl" fontWeight="bold" color="var(--color-text)">
                            Dashboards
                        </Heading>
                        <Text fontSize="sm" color="var(--color-text-muted)" mt={1}>
                            Compare training runs selected by glob patterns or a manual list.
                        </Text>
                    </Box>
                    <Button
                        size="sm"
                        bg="var(--color-primary)"
                        color="var(--color-primary-text)"
                        onClick={() => {
                            setEditingDash(null);
                            setCreating((v) => !v);
                        }}
                    >
                        <LuPlus /> New Dashboard
                    </Button>
                </Flex>

                {creating && (
                    <DashboardForm
                        allJobs={allJobs}
                        saving={saveMut.isPending}
                        onCancel={() => setCreating(false)}
                        onSubmit={(payload) => saveMut.mutate(payload)}
                    />
                )}

                {editingDash && (
                    <DashboardForm
                        key={editingDash.id}
                        initial={editingDash}
                        allJobs={allJobs}
                        saving={saveMut.isPending}
                        onCancel={() => setEditingDash(null)}
                        onSubmit={(payload) => saveMut.mutate(payload)}
                    />
                )}

                {isLoading ? (
                    <Flex justify="center" py={12}>
                        <Spinner />
                    </Flex>
                ) : error ? (
                    <Text color="red.400">Failed to load dashboards: {String(error)}</Text>
                ) : dashboards.length === 0 ? (
                    <Card.Root bg="var(--color-bg-card)" borderColor="var(--color-border)">
                        <Card.Body p={8} textAlign="center">
                            <VStack gap={3}>
                                <LuLayoutDashboard size={32} color="var(--color-text-muted)" />
                                <Text fontWeight="medium" color="var(--color-text)">
                                    No custom dashboards yet
                                </Text>
                                <Text fontSize="sm" color="var(--color-text-muted)" maxW="420px">
                                    Create a dashboard with a glob pattern (e.g. <code>detr_*</code>) or pick specific
                                    runs to compare their metrics and charts side by side.
                                </Text>
                                <Button
                                    size="sm"
                                    bg="var(--color-primary)"
                                    color="var(--color-primary-text)"
                                    onClick={() => setCreating(true)}
                                >
                                    <LuPlus /> Create your first dashboard
                                </Button>
                            </VStack>
                        </Card.Body>
                    </Card.Root>
                ) : (
                    <Flex gap={4} wrap="wrap">
                        {dashboards.map((d) => (
                            <Card.Root
                                key={d.id}
                                bg="var(--color-bg-card)"
                                borderColor="var(--color-border)"
                                flex="1 1 320px"
                                maxW="460px"
                            >
                                <Card.Body p={4}>
                                    <VStack align="stretch" gap={2.5}>
                                        <Flex justify="space-between" align="flex-start" gap={2}>
                                            <Link
                                                to={paths.dashboardDetails(d.id)}
                                                style={{ textDecoration: 'none', flex: 1 }}
                                            >
                                                <Heading size="md" color="var(--color-text)" _hover={{ textDecoration: 'underline' }}>
                                                    {d.name}
                                                </Heading>
                                            </Link>
                                            <HStack gap={1}>
                                                <Button
                                                    size="2xs"
                                                    variant="ghost"
                                                    title="Edit dashboard"
                                                    onClick={() => {
                                                        setCreating(false);
                                                        setEditingDash(d);
                                                    }}
                                                >
                                                    <LuPencil />
                                                </Button>
                                                <Button
                                                    size="2xs"
                                                    variant="ghost"
                                                    colorPalette="red"
                                                    title="Delete dashboard"
                                                    onClick={() => deleteMut.mutate(d.id)}
                                                >
                                                    <LuTrash2 />
                                                </Button>
                                            </HStack>
                                        </Flex>

                                        {d.description && (
                                            <Text fontSize="xs" color="var(--color-text-muted)">
                                                {d.description}
                                            </Text>
                                        )}

                                        <Flex gap={2} wrap="wrap" align="center">
                                            <Badge colorPalette="teal" size="sm">
                                                {d.matched_count} run{d.matched_count === 1 ? '' : 's'}
                                            </Badge>
                                            {d.glob && (
                                                <Badge variant="outline" size="sm" fontFamily="mono">
                                                    glob: {d.glob}
                                                </Badge>
                                            )}
                                            {d.jobs.length > 0 && (
                                                <Badge variant="subtle" size="sm">
                                                    {d.jobs.length} pinned
                                                </Badge>
                                            )}
                                        </Flex>

                                        <Box pt={1}>
                                            <Link
                                                to={paths.dashboardDetails(d.id)}
                                                style={{
                                                    fontSize: '0.8rem',
                                                    fontWeight: 600,
                                                    color: 'var(--color-primary)',
                                                    textDecoration: 'none',
                                                }}
                                            >
                                                Open comparison →
                                            </Link>
                                        </Box>
                                    </VStack>
                                </Card.Body>
                            </Card.Root>
                        ))}
                    </Flex>
                )}
            </VStack>
        </Box>
    );
};

export const DashboardDetailsView: React.FC = () => {
    const { dashboardId } = useParams<{ dashboardId: string }>();
    const paths = useBujangPaths();
    const queryClient = useQueryClient();
    const [tab, setTab] = useCollectionTab();
    const [editing, setEditing] = useState(false);

    const { data: dash, isLoading, error } = useQuery({
        queryKey: ['bujang-dashboard', dashboardId],
        queryFn: () => getDashboard(dashboardId!),
        enabled: !!dashboardId,
    });

    const { data: allJobs = [] } = useQuery({
        queryKey: ['slurm-jobs'],
        queryFn: getSlurmJobs,
        enabled: editing,
        staleTime: 30_000,
    });

    const saveMut = useMutation({
        mutationFn: saveDashboard,
        onSuccess: (saved) => {
            queryClient.invalidateQueries({ queryKey: ['bujang-dashboards'] });
            queryClient.invalidateQueries({ queryKey: ['bujang-dashboard', saved.id] });
            queryClient.invalidateQueries({ queryKey: ['job-data', `@dashboards/${saved.id}`] });
            queryClient.invalidateQueries({ queryKey: ['job-overview-layout', `@dashboards/${saved.id}`] });
            queryClient.invalidateQueries({ queryKey: ['job-data-rows'] });
            setEditing(false);
            toaster.create({ title: `Updated "${saved.name}" (${saved.matched_count} runs)`, type: 'success', duration: 2500 });
        },
        onError: (err: unknown) => {
            toaster.create({ title: 'Failed to update dashboard', description: String(err), type: 'error', duration: 4000 });
        },
    });

    usePageTitle(dash ? `Dashboard · ${dash.name}` : 'Dashboard');

    if (isLoading) {
        return (
            <Flex justify="center" align="center" h="100%" bg="var(--color-bg-page)">
                <Spinner />
            </Flex>
        );
    }

    if (error || !dash || !dashboardId) {
        return (
            <Box p={6} bg="var(--color-bg-page)" h="100%">
                <VStack align="flex-start" gap={3}>
                    <Link to={paths.dashboards()} style={{ color: 'var(--color-primary)', textDecoration: 'none' }}>
                        ← Back to Dashboards
                    </Link>
                    <Text color="red.400">Failed to load dashboard: {String(error ?? 'Not found')}</Text>
                </VStack>
            </Box>
        );
    }

    const header = (
        <VStack align="stretch" gap={3}>
            <Flex justify="space-between" align="center" wrap="wrap" gap={2}>
                <HStack gap={3} wrap="wrap">
                    <Link
                        to={paths.dashboards()}
                        style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '4px',
                            fontSize: '0.85rem',
                            color: 'var(--color-text-muted)',
                            textDecoration: 'none',
                        }}
                    >
                        <LuArrowLeft /> Dashboards
                    </Link>
                    <CollectionTabs tab={tab} onTab={setTab} />
                    <Badge colorPalette="teal" size="sm">
                        {dash.matched_count} run{dash.matched_count === 1 ? '' : 's'}
                    </Badge>
                    {dash.glob && (
                        <Badge variant="outline" size="sm" fontFamily="mono">
                            glob: {dash.glob}
                        </Badge>
                    )}
                    {dash.jobs.length > 0 && (
                        <Badge variant="subtle" size="sm">
                            {dash.jobs.length} pinned
                        </Badge>
                    )}
                </HStack>
                <Button size="xs" variant="outline" onClick={() => setEditing((v) => !v)}>
                    <LuPencil /> {editing ? 'Close editor' : 'Edit runs & glob'}
                </Button>
            </Flex>
            {dash.description && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    {dash.description}
                </Text>
            )}
            {editing && (
                <DashboardForm
                    initial={dash}
                    allJobs={allJobs}
                    saving={saveMut.isPending}
                    onCancel={() => setEditing(false)}
                    onSubmit={(payload) => saveMut.mutate(payload)}
                />
            )}
        </VStack>
    );

    if (tab === 'overview') {
        return (
            <CollectionOverview
                organizer="dashboards"
                value={dashboardId}
                title={dash.name}
                pageTitle={dash.name}
                header={header}
            />
        );
    }

    return (
        <Box p={6} h="100%" bg="var(--color-bg-page)" overflowY="auto">
            <VStack align="stretch" gap={4}>
                <Heading size="xl" fontWeight="bold" color="var(--color-text)">
                    {dash.name}
                </Heading>
                {header}
                {dash.matched_jobs.length === 0 ? (
                    <Text fontSize="sm" color="var(--color-text-muted)">
                        No runs matched. Click <strong>Edit runs &amp; glob</strong> to add a glob pattern or pin runs.
                    </Text>
                ) : (
                    <VStack align="stretch" gap={2}>
                        {dash.matched_jobs.map((j) => (
                            <Card.Root key={j.jr_job_id} bg="var(--color-bg-card)" borderColor="var(--color-border)">
                                <Card.Body py={2.5} px={4}>
                                    <Flex align="center" gap={3} wrap="wrap">
                                        <Link
                                            to={paths.jobLogs(j.slurm_id || '-', j.jr_job_id)}
                                            style={{
                                                fontFamily: 'monospace',
                                                fontSize: '0.85rem',
                                                fontWeight: 600,
                                                color: 'var(--color-primary)',
                                                textDecoration: 'none',
                                            }}
                                        >
                                            {j.jr_job_id}
                                        </Link>
                                        {j.name && j.name !== j.jr_job_id && (
                                            <Text fontSize="sm" color="var(--color-text)">
                                                {j.name}
                                            </Text>
                                        )}
                                        {j.label && (
                                            <Text fontSize="xs" color="var(--color-text-muted)">
                                                {j.label}
                                            </Text>
                                        )}
                                        <Badge size="xs" ml="auto" variant="subtle">
                                            {j.state}
                                        </Badge>
                                    </Flex>
                                </Card.Body>
                            </Card.Root>
                        ))}
                    </VStack>
                )}
            </VStack>
        </Box>
    );
};
