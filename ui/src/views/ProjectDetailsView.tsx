import React from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Badge, Box, Button, Code, HStack, Spinner, Text } from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuFolderGit2, LuLink, LuRefreshCw } from 'react-icons/lu';
import { getProjects, syncProjects } from '../api';
import type { ApiError, ProjectsInfo } from '../types';
import { toaster } from '../toast';
import { useBujangPaths } from '../context';
import { JobsView } from './JobsView';
import { CollectionOverview, CollectionTabs, useCollectionTab } from './CollectionView';
import { PROJECTS_KEY, ProjectArchive, ProjectCard } from './ProjectsView';
import type { Project } from '../types';

/** How many scripts / pipelines / profiles the project has (the details list them) */
const ProjectConfigInline: React.FC<{ project: Project }> = ({ project }) => {
    const n = (items?: string[]) => items?.length ?? 0;
    return (
        <Text as="span" fontSize="xs">
            {n(project.templates)} scripts · {n(project.pipelines)} pipelines · {n(project.profiles)} profiles
        </Text>
    );
};

/** The repository of a project under the heading of its jobs: where the links are, relink */
const ProjectStrip: React.FC<{ name: string; info: ProjectsInfo | undefined }> = ({ name, info }) => {
    const queryClient = useQueryClient();
    const project = info?.projects.find((p) => p.name === name);
    const sync = useMutation({
        mutationFn: () => syncProjects(name),
        onSuccess: (report) => {
            const r = report[name] || {};
            toaster.create({
                title: r.error ? `Cannot link ${name}` : `${r.added?.length ?? 0} links added, ${r.removed?.length ?? 0} removed`,
                description: r.error,
                type: r.error ? 'error' : 'success',
            });
            queryClient.invalidateQueries({ queryKey: PROJECTS_KEY });
        },
        onError: (error: ApiError) => toaster.create({ title: 'Relink failed', description: error.message, type: 'error' }),
    });
    if (!info) return <Spinner size="sm" />;
    if (!project) return <Text color="var(--color-status-failed)">No project {name} is registered.</Text>;
    return (
        <HStack gap={3} wrap="wrap" fontSize="sm" color="var(--color-text-muted)">
            <Code fontSize="xs">{project.target}</Code>
            <ProjectConfigInline project={project} />
            {!project.exists && <Badge colorPalette="red">repository missing</Badge>}
            <Badge variant="subtle"><LuLink /> {project.links} links</Badge>
            <Button size="xs" variant="ghost" loading={sync.isPending} onClick={() => sync.mutate()}><LuRefreshCw /> Relink</Button>
            <ProjectArchive project={project} />
        </HStack>
    );
};

/** One project: its repository, then the jobs page filtered on it */
export const ProjectDetailsView: React.FC = () => {
    const { projectName = '' } = useParams();
    const paths = useBujangPaths();
    const navigate = useNavigate();
    const { data: info } = useQuery<ProjectsInfo>({ queryKey: PROJECTS_KEY, queryFn: getProjects });
    const project = info?.projects.find((p) => p.name === projectName);
    const [details, setDetails] = React.useState(false);
    const [tab, setTab] = useCollectionTab();
    const title = <HStack gap={2} as="span"><LuFolderGit2 /> {projectName}</HStack>;
    if (tab === 'overview') {
        return (
            <CollectionOverview
                organizer="projects"
                value={projectName}
                title={title}
                pageTitle={projectName}
                header={
                    <HStack mt={-3} gap={4} wrap="wrap">
                        <CollectionTabs tab={tab} onTab={setTab} />
                        <Text fontSize="xs" color="var(--color-text-muted)">
                            its layout is saved in the project folder: {project ? `${project.target}/layouts/overview.yaml` : 'layouts/overview.yaml'}
                        </Text>
                    </HStack>
                }
            />
        );
    }

    return (
        <JobsView
            key={projectName}
            filters={{ projects: projectName }}
            pageTitle={projectName}
            title={title}
            submitPath={`${paths.submitJob()}?project=${encodeURIComponent(projectName)}`}
            header={
                <Box mt={-3}>
                    <HStack gap={2} wrap="wrap">
                        <CollectionTabs tab={tab} onTab={setTab} />
                        <ProjectStrip name={projectName} info={info} />
                        {project && (
                            <Button size="xs" variant="ghost" onClick={() => setDetails(!details)}>
                                {details ? 'Hide details' : 'Details'}
                            </Button>
                        )}
                    </HStack>
                    {details && project && info && (
                        <Box mt={3}>
                            <ProjectCard project={project} writable={info.writable} onRemoved={() => navigate(paths.projects())} />
                        </Box>
                    )}
                </Box>
            }
        />
    );
};
