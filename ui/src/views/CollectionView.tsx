import React from 'react';
import { useSearchParams } from 'react-router-dom';
import { Box, Button, Group, Heading, HStack, VStack } from '@chakra-ui/react';
import { LuChartLine, LuList } from 'react-icons/lu';
import { collectionId } from '../api';
import type { CollectionScope } from '../types';
import { usePageTitle } from '../hooks/usePageTitle';
import { JobDataOverview } from './JobDataOverview';
import { CollectionNotes } from './CollectionNotes';

export type CollectionTab = 'jobs' | 'overview';

/** The tab of a collection page (experiment, group, project), in the URL: the Overview, else ?view=jobs */
export function useCollectionTab(): [CollectionTab, (tab: CollectionTab) => void] {
    const [params, setParams] = useSearchParams();
    const tab: CollectionTab = params.get('view') === 'jobs' ? 'jobs' : 'overview';
    const setTab = (next: CollectionTab) => {
        const out = new URLSearchParams(params);
        if (next === 'jobs') out.set('view', 'jobs');
        else out.delete('view');
        setParams(out, { replace: true });
    };
    return [tab, setTab];
}

/** Overview | Jobs */
export const CollectionTabs: React.FC<{ tab: CollectionTab; onTab: (tab: CollectionTab) => void }> = ({ tab, onTab }) => (
    <Group attached>
        {([['overview', 'Overview', LuChartLine], ['jobs', 'Jobs', LuList]] as const).map(([key, label, Icon]) => (
            <Button
                key={key}
                size="xs"
                variant={tab === key ? 'solid' : 'outline'}
                bg={tab === key ? 'var(--color-primary)' : undefined}
                color={tab === key ? 'var(--color-primary-text)' : 'var(--color-text)'}
                onClick={() => onTab(key)}
                aria-pressed={tab === key}
            >
                <Icon /> {label}
            </Button>
        ))}
    </Group>
);

/**
 * The Overview of a collection: the panels of a job's Overview over the data of all its jobs (a line per
 * job, the jobs compared in a table), with a layout of its own (a project's in its repository).
 */
export const CollectionOverview: React.FC<{
    organizer: CollectionScope;
    value: string;
    title: React.ReactNode;
    pageTitle: string;
    /** under the heading: the tabs, links */
    header?: React.ReactNode;
}> = ({ organizer, value, title, pageTitle, header }) => {
    usePageTitle(`${pageTitle} · Overview`);
    return (
        <Box p={6} h="100%" bg="var(--color-bg-page)" overflowY="auto">
            <VStack align="stretch" gap={4}>
                <HStack gap={3}>
                    <Heading size="xl" fontWeight="bold" color="var(--color-text)">{title}</Heading>
                </HStack>
                {header}
                <CollectionNotes key={`note/${organizer}/${value}`} organizer={organizer} value={value} />
                <JobDataOverview key={`${organizer}/${value}`} jrJobId={collectionId(organizer, value)} />
            </VStack>
        </Box>
    );
};
