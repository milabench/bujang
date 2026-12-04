import React from 'react';
import { NavLink } from 'react-router-dom';
import { Box, HStack, Text, VStack } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import type { IconType } from 'react-icons';
import { LuFlaskConical, LuTags } from 'react-icons/lu';
import { getOrganizerValues } from '../api';
import type { BujangPaths } from '../paths';
import type { OrganizerValuesPage } from '../types';
import { useBujangPaths } from '../context';
import { Tooltip } from './tooltip';

/** The organizers with a page of their own: their labels, icons and links */
export interface OrganizerPage {
    label: string;
    /** one of them ("experiment") */
    singular: string;
    icon: IconType;
    list: (paths: BujangPaths) => string;
    detail: (paths: BujangPaths, value: string) => string;
}

export const ORGANIZER_PAGES: Record<'experiments' | 'groups', OrganizerPage> = {
    experiments: {
        label: 'Experiments',
        singular: 'experiment',
        icon: LuFlaskConical,
        list: (p) => p.experiments(),
        detail: (p, v) => p.experimentDetails(v),
    },
    groups: {
        label: 'Groups',
        singular: 'group',
        icon: LuTags,
        list: (p) => p.groups(),
        detail: (p, v) => p.groupDetails(v),
    },
};

export interface BujangOrganizerNavProps {
    /** "experiments" or "groups" */
    organizer: keyof typeof ORGANIZER_PAGES;
    /** how many values to show, the most recent first (default 5) */
    limit?: number;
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
 * A sidebar section for the experiments or the groups: its header opens the page of all of them, then
 * the most recent ones (5). Shows nothing while there are none. Opt-in: bujangRoutes({ organizers: true }).
 */
export const BujangOrganizerNav: React.FC<BujangOrganizerNavProps> = ({ organizer, limit = 5, collapsed = false, onNavigate }) => {
    const paths = useBujangPaths();
    const page = ORGANIZER_PAGES[organizer];
    const { data } = useQuery<OrganizerValuesPage>({
        queryKey: ['bujang-organizer-values', organizer, 'nav', limit],
        queryFn: () => getOrganizerValues(organizer, { sort: 'last', limit }),
        staleTime: 30_000,
        refetchInterval: 60_000,
        retry: false,
    });
    if (!data || data.total === 0) return null;
    const Icon = page.icon;

    return (
        <Box>
            {collapsed ? (
                <Box borderTopWidth="1px" borderColor="var(--color-border)" mx={2} mb={1} />
            ) : (
                <HStack justify="space-between" px={3} mb={1}>
                    <NavLink to={page.list(paths)} end onClick={onNavigate}>
                        <Text fontSize="xs" fontWeight="semibold" letterSpacing="wide" textTransform="uppercase"
                              color="var(--color-text-muted)" _hover={{ color: 'var(--color-text)' }}>
                            {page.label}
                        </Text>
                    </NavLink>
                    {data.total > data.values.length && (
                        <NavLink to={page.list(paths)} end onClick={onNavigate}>
                            <Text fontSize="xs" color="var(--color-text-muted)" _hover={{ color: 'var(--color-text)' }}>
                                all {data.total}
                            </Text>
                        </NavLink>
                    )}
                </HStack>
            )}
            <VStack as="ul" align="stretch" gap={0.5} listStyleType="none" m={0} p={0}>
                {data.values.map((v) => (
                    <li key={v.value}>
                        <Tooltip content={collapsed ? `${page.singular} ${v.value}` : `${v.jobs} jobs`} positioning={{ placement: 'right' }} showArrow>
                            <NavLink to={page.detail(paths, v.value)} onClick={onNavigate} aria-label={collapsed ? v.value : undefined}>
                                {({ isActive }) => (
                                    <HStack {...itemStyle(isActive, collapsed)}>
                                        <Icon size={16} />
                                        {!collapsed && <Text as="span" truncate flex={1}>{v.value}</Text>}
                                        {!collapsed && <Text as="span" fontSize="xs" color="var(--color-text-muted)">{v.jobs}</Text>}
                                    </HStack>
                                )}
                            </NavLink>
                        </Tooltip>
                    </li>
                ))}
            </VStack>
        </Box>
    );
};
