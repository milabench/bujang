import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { Badge, Box, Button, Code, Heading, HStack, Input, Spinner, Text, VStack } from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuBot, LuFolderGit2, LuLink, LuPlus, LuRefreshCw, LuTrash2 } from 'react-icons/lu';
import { getProjects, registerProject, removeProject, syncProjects } from '../api';
import type { ApiError, Project, ProjectsInfo } from '../types';
import { LinkableCard, useHashScroll } from '../components/LinkableCard';
import { Tooltip } from '../components/tooltip';
import { toaster } from '../toast';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';

const PROJECTS_KEY = ['bujang-projects'];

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

const ProjectCard: React.FC<{ project: Project; writable: boolean }> = ({ project, writable }) => {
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
        },
        onError: fail('Removal failed'),
    });
    const jobsLink = `${paths.jobs()}?projects=${encodeURIComponent(project.name)}`;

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
                    Jobs are linked in <Code fontSize="xs">{project.target}</Code>
                </Text>
                <Text color="var(--color-text-muted)">
                    Tag a job: <Code fontSize="xs">project="{project.name}"</Code> (MCP <Code fontSize="xs">submit_job</Code> /{' '}
                    <Code fontSize="xs">run_pipeline</Code>, the Submit page), or <Code fontSize="xs">export BUJANG_PROJECT={project.name}</Code> in the script.
                </Text>
            </VStack>
        </LinkableCard>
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
