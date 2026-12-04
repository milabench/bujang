import React, { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Badge, Box, Button, Code, Heading, HStack, Input, Spinner, Text, VStack } from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuArchive, LuBot, LuFolderGit2, LuLink, LuPlus, LuRefreshCw, LuTrash2 } from 'react-icons/lu';
import { getProjects, janitorArchive, registerProject, removeProject, syncProjects } from '../api';
import type { ApiError, JanitorArchiveResult, Project, ProjectsInfo } from '../types';
import { LinkableCard, useHashScroll } from '../components/LinkableCard';
import { Tooltip } from '../components/tooltip';
import { toaster } from '../toast';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';

export const PROJECTS_KEY = ['bujang-projects'];

const inputStyle = {
    bg: 'var(--color-input-bg)',
    borderColor: 'var(--color-input-border)',
    color: 'var(--color-text)',
} as const;

const errorMessage = (error: unknown) => (error as ApiError)?.message || String(error);
const fail = (title: string) => (error: unknown) =>
    toaster.create({ title, description: errorMessage(error), type: 'error', closable: true });

/** The last folder of a path, as a project name ("~/work/my repo/" -> "my-repo") */
function nameFromPath(path: string): string {
    const last = path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || '';
    return last.replace(/[^A-Za-z0-9._@+=,-]+/g, '-').replace(/^[^A-Za-z0-9]+/, '');
}

const Label: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Text fontSize="xs" fontWeight="semibold" color="var(--color-text-muted)" mb={1}>{children}</Text>
);

const RegisterCard: React.FC<{ info: ProjectsInfo }> = ({ info }) => {
    const queryClient = useQueryClient();
    const navigate = useNavigate();
    const paths = useBujangPaths();
    const [path, setPath] = useState('');
    const [name, setName] = useState('');
    const [folder, setFolder] = useState('');
    const register = useMutation({
        mutationFn: () => registerProject({ name: name || nameFromPath(path), path, folder: folder || undefined }),
        onSuccess: (out) => {
            const linked = out.sync?.added?.length ?? 0;
            toaster.create({
                title: `Project ${out.project.name} registered`,
                description: `${out.project.path}/${out.project.folder}${linked ? `: ${linked} jobs linked` : ''}`,
                type: 'success',
            });
            setPath(''); setName(''); setFolder('');
            queryClient.invalidateQueries({ queryKey: PROJECTS_KEY });
            navigate(paths.projectDetails(out.project.name));
        },
        onError: fail('Registration failed'),
    });
    const effectiveName = name || nameFromPath(path);

    return (
        <LinkableCard id="register" icon={<LuPlus />} title="Register a repository"
                      subtitle="bujang makes a folder inside it and links there every job tagged for the project">
            {!info.writable ? (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    This server is read-only (the host did not turn editing on): projects are registered from a
                    server started with <Code fontSize="xs">bujang serve</Code>, or in <Code fontSize="xs">projects.yaml</Code> of the local cache.
                </Text>
            ) : (
                <VStack align="stretch" gap={3}>
                    <HStack gap={3} align="flex-end" wrap="wrap">
                        <Box flex="2" minW="260px">
                            <Label>Repository path (on the bujang server's machine)</Label>
                            <Input {...inputStyle} size="sm" placeholder="/home/me/work/my-repo" value={path}
                                   onChange={(e) => setPath(e.target.value)} fontFamily="mono" />
                        </Box>
                        <Box flex="1" minW="160px">
                            <Label>Name</Label>
                            <Input {...inputStyle} size="sm" placeholder={nameFromPath(path) || 'my-repo'} value={name}
                                   onChange={(e) => setName(e.target.value)} />
                        </Box>
                        <Box flex="1" minW="140px">
                            <Label>Folder inside the repository</Label>
                            <Input {...inputStyle} size="sm" placeholder={info.default_folder} value={folder}
                                   onChange={(e) => setFolder(e.target.value)} fontFamily="mono" />
                        </Box>
                        <Button size="sm" colorPalette="blue" disabled={!path.trim() || !effectiveName}
                                loading={register.isPending} onClick={() => register.mutate()}>
                            <LuPlus /> Register
                        </Button>
                    </HStack>
                    {path.trim() && (
                        <Text fontSize="xs" color="var(--color-text-muted)">
                            Jobs submitted with <Code fontSize="xs">project="{effectiveName}"</Code> will show in{' '}
                            <Code fontSize="xs">{path.replace(/\/+$/, '')}/{folder || info.default_folder}/&lt;job id&gt;</Code>.
                            The folder gets a README for the agents working there and a <Code fontSize="xs">.gitignore</Code>.
                        </Text>
                    )}
                </VStack>
            )}
        </LinkableCard>
    );
};

export const ProjectCard: React.FC<{ project: Project; writable: boolean; onRemoved?: () => void }> = ({ project, writable, onRemoved }) => {
    const paths = useBujangPaths();
    const queryClient = useQueryClient();
    const [confirm, setConfirm] = useState(false);
    const sync = useMutation({
        mutationFn: () => syncProjects(project.name),
        onSuccess: (report) => {
            const r = report[project.name] || {};
            toaster.create({
                title: r.error ? `Cannot link ${project.name}` : `${project.name}: ${r.added?.length ?? 0} links added, ${r.removed?.length ?? 0} removed`,
                description: r.error,
                type: r.error ? 'error' : 'success',
            });
            queryClient.invalidateQueries({ queryKey: PROJECTS_KEY });
        },
        onError: fail('Sync failed'),
    });
    const remove = useMutation({
        mutationFn: () => removeProject(project.name),
        onSuccess: (out) => {
            toaster.create({ title: `Project ${project.name} removed`, description: `${out.removed.length} links removed from the repository`, type: 'success' });
            queryClient.invalidateQueries({ queryKey: PROJECTS_KEY });
            onRemoved?.();
        },
        onError: fail('Removal failed'),
    });
    const jobsLink = paths.projectDetails(project.name);

    return (
        <LinkableCard
            id={`project-${project.name}`}
            icon={<LuFolderGit2 />}
            title={project.name}
            subtitle={<Code fontSize="xs" bg="transparent" color="var(--color-text-muted)" p={0}>{project.path}</Code>}
            actions={
                <HStack gap={1}>
                    <Tooltip content="Add the missing links, remove the stale ones" showArrow>
                        <Button size="xs" variant="ghost" loading={sync.isPending} onClick={() => sync.mutate()}><LuRefreshCw /> Relink</Button>
                    </Tooltip>
                    {writable && (confirm ? (
                        <>
                            <Button size="xs" colorPalette="red" loading={remove.isPending} onClick={() => remove.mutate()}>Remove the links</Button>
                            <Button size="xs" variant="ghost" onClick={() => setConfirm(false)}>Cancel</Button>
                        </>
                    ) : (
                        <Tooltip content="Forget the project: its links leave the repository, the jobs stay" showArrow>
                            <Button size="xs" variant="ghost" colorPalette="red" onClick={() => setConfirm(true)}><LuTrash2 /></Button>
                        </Tooltip>
                    ))}
                </HStack>
            }
        >
            <VStack align="stretch" gap={2} fontSize="sm" color="var(--color-text)">
                <HStack gap={2} wrap="wrap">
                    {!project.exists && <Badge colorPalette="red">repository missing</Badge>}
                    {project.exists && !project.git && <Badge colorPalette="orange" variant="subtle">not a git repository</Badge>}
                    <Link to={jobsLink}>
                        <Badge variant="outline" cursor="pointer">{project.jobs} jobs</Badge>
                    </Link>
                    <Badge variant="subtle"><LuLink /> {project.links} links</Badge>
                </HStack>
                <Text color="var(--color-text-muted)">
                    bujang folder <Code fontSize="xs">{project.target}</Code>, jobs linked in <Code fontSize="xs">{project.jobs_dir}</Code>
                </Text>
                <ProjectConfig project={project} />
                <ProjectArchive project={project} />
                <Text color="var(--color-text-muted)">
                    Tag a job: <Code fontSize="xs">project="{project.name}"</Code> (MCP <Code fontSize="xs">submit_job</Code> /{' '}
                    <Code fontSize="xs">run_pipeline</Code>, the Submit page), or <Code fontSize="xs">export BUJANG_PROJECT={project.name}</Code> in the script.
                </Text>
            </VStack>
        </LinkableCard>
    );
};

/**
 * Archive the jobs of a project: their folders move out of the local cache into the project's jobs/,
 * where their links were (a preview first). Jobs not over or still on their cluster stay.
 */
export const ProjectArchive: React.FC<{ project: Project }> = ({ project }) => {
    const queryClient = useQueryClient();
    const [plan, setPlan] = useState<JanitorArchiveResult | null>(null);
    const preview = useMutation({
        mutationFn: () => janitorArchive({ organizer: 'projects', value: project.name, dry_run: true }),
        onSuccess: setPlan,
        onError: fail('Preview failed'),
    });
    const apply = useMutation({
        mutationFn: () => janitorArchive({ organizer: 'projects', value: project.name, dry_run: false }),
        onSuccess: (out) => {
            setPlan(null);
            toaster.create({
                title: `Archived ${out.moved?.length ?? 0} job folders into ${project.jobs_dir}`,
                description: out.skipped.length ? `${out.skipped.length} left where they are` : undefined,
                type: 'success',
            });
            queryClient.invalidateQueries({ queryKey: PROJECTS_KEY });
        },
        onError: fail('Archive failed'),
    });
    const moving = plan?.would_move ?? [];
    return (
        <Box>
            <Tooltip content="Move the job folders of the project into its repository, in place of their links" showArrow>
                <Button size="xs" variant="ghost" loading={preview.isPending} onClick={() => preview.mutate()}>
                    <LuArchive /> Archive
                </Button>
            </Tooltip>
            {plan && (
                <VStack align="stretch" gap={2} mt={2} p={3} borderWidth="1px" borderRadius="md" borderColor="var(--color-border)" fontSize="sm">
                    {moving.length === 0
                        ? <Text color="var(--color-text-muted)">Nothing to archive.</Text>
                        : (
                            <Text color="var(--color-text)">
                                {moving.length} job folders move into <Code fontSize="xs">{project.jobs_dir}</Code>: they leave the
                                local cache and live in the repository from then on (deleting them there deletes the jobs).
                            </Text>
                        )}
                    {plan.skipped.length > 0 && (
                        <Box maxH="120px" overflowY="auto" fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">
                            {plan.skipped.map(s => <Box key={s.jr_job_id}>{s.jr_job_id}: {s.reason}</Box>)}
                        </Box>
                    )}
                    <HStack gap={2}>
                        {moving.length > 0 && (
                            <Button size="xs" colorPalette="blue" loading={apply.isPending} onClick={() => apply.mutate()}>
                                Move {moving.length} folders
                            </Button>
                        )}
                        <Button size="xs" variant="ghost" onClick={() => setPlan(null)}>Cancel</Button>
                    </HStack>
                </VStack>
            )}
        </Box>
    );
};

/** The scripts, pipelines and profiles of a project (files of its bujang folder) */
export const ProjectConfig: React.FC<{ project: Project }> = ({ project }) => {
    const paths = useBujangPaths();
    const groups: [string, string[], (name: string) => string | null][] = [
        ['scripts', project.templates ?? [], (name) => `${paths.submitJob()}?template=${encodeURIComponent(name)}&project=${encodeURIComponent(project.name)}`],
        ['pipelines', project.pipelines ?? [], (name) => paths.pipelineDetails(name)],
        ['profiles', project.profiles ?? [], () => null],
    ];
    const prefix = `${project.name}:`;
    const empty = groups.every(([, items]) => items.length === 0);
    return (
        <VStack align="stretch" gap={1} color="var(--color-text-muted)">
            {groups.map(([label, items, to]) => items.length > 0 && (
                <HStack key={label} gap={2} wrap="wrap" align="baseline">
                    <Text fontSize="xs" fontWeight="semibold" w="70px">{label}</Text>
                    {items.map((item) => {
                        const short = item.startsWith(prefix) ? item.slice(prefix.length) : item;
                        const link = to(item);
                        const badge = <Badge key={item} variant="subtle" cursor={link ? 'pointer' : undefined} title={item}>{short}</Badge>;
                        return link ? <Link key={item} to={link}>{badge}</Link> : badge;
                    })}
                </HStack>
            ))}
            {empty && (
                <Text fontSize="xs">
                    No scripts, pipelines or profiles yet: add <Code fontSize="xs">scripts/&lt;cluster&gt;/*.sh</Code>,{' '}
                    <Code fontSize="xs">scripts/&lt;cluster&gt;/pipeline/*.json</Code>, <Code fontSize="xs">profiles.yaml</Code> or{' '}
                    <Code fontSize="xs">clusters.yaml</Code> to the bujang folder, they are named <Code fontSize="xs">{prefix}&lt;name&gt;</Code>.
                </Text>
            )}
        </VStack>
    );
};

const AgentsCard: React.FC<{ argument: string }> = ({ argument }) => (
    <LinkableCard id="agents" icon={<LuBot />} title="Coding agents" subtitle="how an agent working in a repository tags its jobs">
        <VStack align="stretch" gap={2} fontSize="sm" color="var(--color-text-muted)">
            <Text>
                The MCP server tells the agents to call <Code fontSize="xs">list_projects</Code>, compare the paths with their
                working directory, and pass <Code fontSize="xs">project=&lt;name&gt;</Code> to <Code fontSize="xs">submit_job</Code> and{' '}
                <Code fontSize="xs">run_pipeline</Code>. The README bujang puts in the repository folder says the same, for an agent that
                reads the repository first.
            </Text>
            <Text>
                A project keeps its own scripts, pipelines and profiles in its bujang folder, named{' '}
                <Code fontSize="xs">&lt;project&gt;:&lt;name&gt;</Code>: an agent edits them as files of the repository (or with{' '}
                <Code fontSize="xs">save_template</Code> / <Code fontSize="xs">save_pipeline</Code> / <Code fontSize="xs">save_profile</Code>{' '}
                and <Code fontSize="xs">project=</Code>). Using one tags the job with the project; in a project pipeline a bare name finds
                the project's first.
            </Text>
            <Text>
                A job script can tag itself with <Code fontSize="xs">export {argument}=&lt;name&gt;</Code>. A pipeline run tagged for a
                project brings its steps (they show inside the run folder). An unknown project name is refused at submission.
            </Text>
        </VStack>
    </LinkableCard>
);

export const ProjectsView: React.FC = () => {
    usePageTitle('Projects');
    const queryClient = useQueryClient();
    const { data, isLoading, error, refetch, isFetching } = useQuery<ProjectsInfo>({
        queryKey: PROJECTS_KEY,
        queryFn: getProjects,
    });
    useHashScroll(!!data);
    const syncAll = useMutation({
        mutationFn: () => syncProjects(),
        onSuccess: (report) => {
            const added = Object.values(report).reduce((n, r) => n + (r.added?.length ?? 0), 0);
            const removed = Object.values(report).reduce((n, r) => n + (r.removed?.length ?? 0), 0);
            toaster.create({ title: `${added} links added, ${removed} removed`, type: 'success' });
            queryClient.invalidateQueries({ queryKey: PROJECTS_KEY });
        },
        onError: fail('Sync failed'),
    });

    return (
        <Box p={6} maxW="1200px">
            <HStack mb={2} gap={3} color="var(--color-text)" justify="space-between" wrap="wrap">
                <HStack gap={3}>
                    <LuFolderGit2 size={24} />
                    <Heading size="lg">Projects</Heading>
                </HStack>
                <HStack gap={1}>
                    {!!data?.projects.length && (
                        <Button size="sm" variant="ghost" loading={syncAll.isPending} onClick={() => syncAll.mutate()}><LuLink /> Relink all</Button>
                    )}
                    <Button size="sm" variant="ghost" loading={isFetching} onClick={() => refetch()}><LuRefreshCw /> Refresh</Button>
                </HStack>
            </HStack>
            <Text mb={6} color="var(--color-text-muted)">
                Code repositories on this machine. The jobs submitted for a project show inside its repository as links to their
                job folders (logs, <Code fontSize="xs">output/</Code>), so the results sit next to the code that made them.
            </Text>
            {isLoading && <Spinner />}
            {error && <Text color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {data && (
                <VStack align="stretch" gap={6}>
                    {!data.enabled && (
                        <Box p={3} borderWidth="1px" borderRadius="md" borderColor="var(--color-status-failed)" color="var(--color-text)" fontSize="sm">
                            The <Code fontSize="xs">projects</Code> organizer is not loaded (the <Code fontSize="xs">organizers</Code> setting
                            leaves it out): jobs are tagged but nothing is linked into the repositories.
                        </Box>
                    )}
                    <RegisterCard info={data} />
                    {data.projects.length === 0
                        ? <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">No project registered yet.</Text>
                        : data.projects.map(p => <ProjectCard key={p.name} project={p} writable={data.writable} />)}
                    <AgentsCard argument={data.argument} />
                </VStack>
            )}
        </Box>
    );
};
