import React from 'react';
import { NavLink } from 'react-router-dom';
import { Box, HStack, IconButton, Text, VStack } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { LuFolderGit2, LuPlus } from 'react-icons/lu';
import { getProjects } from '../api';
import type { ProjectsInfo } from '../types';
import { useBujangPaths } from '../context';
import { Tooltip } from './tooltip';

/** The registered projects (GET /projects), shared with the Projects pages */
export function useBujangProjects() {
    return useQuery<ProjectsInfo>({ queryKey: ['bujang-projects'], queryFn: getProjects, staleTime: 30_000, retry: false });
}

export interface BujangProjectsNavProps {
    /** icons only (a collapsed side panel) */
    collapsed?: boolean;
    /** called when a link is followed (close a drawer) */
    onNavigate?: () => void;
}

const itemStyle = (isActive: boolean, collapsed: boolean) => ({
    gap: 3,
    px: collapsed ? 0 : 3,
    py: 1.5,
    justify: collapsed ? 'center' : 'flex-start',
    borderRadius: 'md',
    fontSize: 'sm',
    fontWeight: isActive ? 'semibold' : 'normal',
    color: isActive ? 'var(--color-primary)' : 'var(--color-text)',
    bg: isActive ? 'var(--color-bg-hover)' : 'transparent',
    _hover: { bg: 'var(--color-bg-hover)' },
}) as const;

/**
 * A sidebar section of its own: "Projects" (the Projects page), a + to register a repository, and a
 * quick link to each project (its jobs). Opt-in: mount it with `bujangRoutes({ projects: true })`.
 */
export const BujangProjectsNav: React.FC<BujangProjectsNavProps> = ({ collapsed = false, onNavigate }) => {
    const paths = useBujangPaths();
    const { data } = useBujangProjects();
    const projects = data?.projects ?? [];

    return (
        <Box>
            <HStack justify={collapsed ? 'center' : 'space-between'} px={collapsed ? 0 : 3} mb={1}>
                {collapsed ? (
                    <Box borderTopWidth="1px" borderColor="var(--color-border)" w="100%" />
                ) : (
                    <NavLink to={paths.projects()} end onClick={onNavigate}>
                        <Text fontSize="xs" fontWeight="semibold" letterSpacing="wide" textTransform="uppercase"
                              color="var(--color-text-muted)" _hover={{ color: 'var(--color-text)' }}>
                            Projects
                        </Text>
                    </NavLink>
                )}
                {!collapsed && data?.writable !== false && (
                    <Tooltip content="Register a repository" positioning={{ placement: 'right' }} showArrow>
                        <NavLink to={paths.projects('register')} onClick={onNavigate} aria-label="Register a repository">
                            <IconButton as="span" aria-label="Register a repository" size="2xs" variant="ghost" color="var(--color-text-muted)">
                                <LuPlus />
                            </IconButton>
                        </NavLink>
                    </Tooltip>
                )}
            </HStack>
            <VStack as="ul" align="stretch" gap={0.5} listStyleType="none" m={0} p={0}>
                {collapsed && (
                    <li>
                        <Tooltip content="Projects" positioning={{ placement: 'right' }} showArrow>
                            <NavLink to={paths.projects()} end onClick={onNavigate} aria-label="Projects">
                                {({ isActive }) => <HStack {...itemStyle(isActive, true)}><LuPlus size={16} /></HStack>}
                            </NavLink>
                        </Tooltip>
                    </li>
                )}
                {projects.map((p) => (
                    <li key={p.name}>
                        <Tooltip content={collapsed ? p.name : p.path} positioning={{ placement: 'right' }} showArrow>
                            <NavLink to={paths.projectDetails(p.name)} onClick={onNavigate} aria-label={collapsed ? p.name : undefined}>
                                {({ isActive }) => (
                                    <HStack {...itemStyle(isActive, collapsed)}>
                                        <LuFolderGit2 size={16} color={p.exists ? undefined : 'var(--color-status-failed)'} />
                                        {!collapsed && <Text as="span" truncate flex={1}>{p.name}</Text>}
                                        {!collapsed && p.jobs > 0 && (
                                            <Text as="span" fontSize="xs" color="var(--color-text-muted)">{p.jobs}</Text>
                                        )}
                                    </HStack>
                                )}
                            </NavLink>
                        </Tooltip>
                    </li>
                ))}
                {!collapsed && projects.length === 0 && data && (
                    <Text px={3} fontSize="xs" color="var(--color-text-muted)" fontStyle="italic">none yet</Text>
                )}
            </VStack>
        </Box>
    );
};
