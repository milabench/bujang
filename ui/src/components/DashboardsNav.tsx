import React from 'react';
import { NavLink } from 'react-router-dom';
import { Box, HStack, Text, VStack } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { LuLayoutDashboard } from 'react-icons/lu';
import { getDashboards } from '../api';
import { useBujangPaths } from '../context';
import { Tooltip } from './tooltip';

export interface BujangDashboardsNavProps {
    /** how many dashboards to show, most recently updated first (default 5) */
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
 * Sidebar section for custom Dashboards (matching BujangOrganizerNav for Groups & Experiments):
 * header opens the Dashboards page to create/manage dashboards, followed by the most recent ones.
 */
export const BujangDashboardsNav: React.FC<BujangDashboardsNavProps> = ({
    limit = 5,
    collapsed = false,
    onNavigate,
}) => {
    const paths = useBujangPaths();
    const { data } = useQuery({
        queryKey: ['bujang-dashboards'],
        queryFn: getDashboards,
        staleTime: 30_000,
        refetchInterval: 60_000,
        retry: false,
    });
    const all = data?.dashboards ?? [];
    const shown = all.slice(0, limit);

    return (
        <Box mb={2}>
            {collapsed ? (
                <Tooltip content="Dashboards" positioning={{ placement: 'right' }} showArrow>
                    <NavLink to={paths.dashboards()} end onClick={onNavigate} aria-label="Dashboards">
                        {({ isActive }) => (
                            <HStack {...itemStyle(isActive, true)}>
                                <LuLayoutDashboard size={16} />
                            </HStack>
                        )}
                    </NavLink>
                </Tooltip>
            ) : (
                <HStack justify="space-between" px={3} mb={1}>
                    <NavLink to={paths.dashboards()} end onClick={onNavigate}>
                        <Text
                            fontSize="xs"
                            fontWeight="semibold"
                            letterSpacing="wide"
                            textTransform="uppercase"
                            color="var(--color-text-muted)"
                            _hover={{ color: 'var(--color-text)' }}
                        >
                            Dashboards
                        </Text>
                    </NavLink>
                    <NavLink to={paths.dashboards()} end onClick={onNavigate}>
                        <Text fontSize="xs" color="var(--color-text-muted)" _hover={{ color: 'var(--color-text)' }}>
                            {all.length > shown.length ? `all ${all.length}` : '+ new'}
                        </Text>
                    </NavLink>
                </HStack>
            )}
            {shown.length > 0 && (
                <VStack as="ul" align="stretch" gap={0.5} listStyleType="none" m={0} p={0}>
                    {shown.map((d) => (
                        <li key={d.id}>
                            <Tooltip
                                content={collapsed ? `Dashboard: ${d.name}` : `${d.matched_count} run${d.matched_count === 1 ? '' : 's'}`}
                                positioning={{ placement: 'right' }}
                                showArrow
                            >
                                <NavLink
                                    to={paths.dashboardDetails(d.id)}
                                    onClick={onNavigate}
                                    aria-label={collapsed ? d.name : undefined}
                                >
                                    {({ isActive }) => (
                                        <HStack {...itemStyle(isActive, collapsed)}>
                                            <LuLayoutDashboard size={16} />
                                            {!collapsed && <Text as="span" truncate flex={1}>{d.name}</Text>}
                                            {!collapsed && (
                                                <Text as="span" fontSize="xs" color="var(--color-text-muted)">
                                                    {d.matched_count}
                                                </Text>
                                            )}
                                        </HStack>
                                    )}
                                </NavLink>
                            </Tooltip>
                        </li>
                    ))}
                </VStack>
            )}
        </Box>
    );
};
