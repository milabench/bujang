import React, { useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { Badge, Box, Button, Heading, HStack, Input, NativeSelect, Spinner, Table, Text } from '@chakra-ui/react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { LuChevronLeft, LuChevronRight, LuSearch } from 'react-icons/lu';
import { getOrganizerValues } from '../api';
import type { ApiError, OrganizerValuesPage } from '../types';
import { ORGANIZER_PAGES } from '../components/OrganizerNav';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';
import { JobsView } from './JobsView';
import { CollectionOverview, CollectionTabs, useCollectionTab } from './CollectionView';
import { GROUP_PALETTES, GROUP_SWATCH_HEX, groupColorPalette, setGroupColor, useGroupColors } from '../jobStatus';

const PAGE_SIZES = [25, 50, 100];
type Sort = 'last' | 'name' | 'jobs';

const inputStyle = {
    bg: 'var(--color-input-bg)',
    borderColor: 'var(--color-input-border)',
    color: 'var(--color-text)',
} as const;

const when = (ts: number | null) => (ts ? new Date(ts * 1000).toLocaleString() : '—');

function ago(ts: number | null): string {
    if (!ts) return '—';
    const s = Date.now() / 1000 - ts;
    if (s < 60) return 'just now';
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} d ago`;
}

/** The value typed, given to the query a moment after the last key */
function useDebounced<T>(value: T, ms = 250): T {
    const [out, setOut] = useState(value);
    useEffect(() => {
        const timer = window.setTimeout(() => setOut(value), ms);
        return () => window.clearTimeout(timer);
    }, [value, ms]);
    return out;
}

/**
 * Every experiment (or group): a table with their job count and last activity, searched by name and
 * paginated on the server. The search, sort, page and page size are in the URL.
 */
export const OrganizerValuesView: React.FC<{ organizer: keyof typeof ORGANIZER_PAGES }> = ({ organizer }) => {
    const page = ORGANIZER_PAGES[organizer];
    usePageTitle(page.label);
    const paths = useBujangPaths();
    const [params, setParams] = useSearchParams();
    const [search, setSearch] = useState(params.get('q') ?? '');
    const query = useDebounced(search.trim());
    const sort = (['last', 'name', 'jobs'].includes(params.get('sort') ?? '') ? params.get('sort') : 'last') as Sort;
    const size = PAGE_SIZES.includes(Number(params.get('size'))) ? Number(params.get('size')) : PAGE_SIZES[0];
    const index = Math.max(0, Number(params.get('page')) || 0);

    const update = (changes: Record<string, string | null>) => {
        const next = new URLSearchParams(params);
        for (const [k, v] of Object.entries(changes)) {
            if (v === null || v === '') next.delete(k);
            else next.set(k, v);
        }
        setParams(next, { replace: true });
    };
    // a new search starts on the first page
    useEffect(() => {
        if ((params.get('q') ?? '') !== query) update({ q: query, page: null });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [query]);

    const { data, isLoading, isFetching, error } = useQuery<OrganizerValuesPage>({
        queryKey: ['bujang-organizer-values', organizer, query, sort, index, size],
        queryFn: () => getOrganizerValues(organizer, { search: query, sort, offset: index * size, limit: size }),
        placeholderData: keepPreviousData,
        staleTime: 15_000,
    });
    const total = data?.total ?? 0;
    const pages = Math.max(1, Math.ceil(total / size));
    const Icon = page.icon;
    const groupColors = useGroupColors();
    const isGroups = organizer === 'groups';

    const header = (key: Sort, label: string, align?: 'end') => (
        <Table.ColumnHeader textAlign={align} color="var(--color-text-muted)">
            <Button size="xs" variant="ghost" px={1} fontWeight={sort === key ? 'bold' : 'semibold'}
                    color={sort === key ? 'var(--color-primary)' : 'var(--color-text-muted)'}
                    onClick={() => update({ sort: key === 'last' ? null : key, page: null })}>
                {label}
            </Button>
        </Table.ColumnHeader>
    );

    return (
        <Box p={6} maxW="1200px">
            <HStack mb={2} gap={3} color="var(--color-text)">
                <Icon size={24} />
                <Heading size="lg">{page.label}</Heading>
                {isFetching && <Spinner size="sm" />}
            </HStack>
            <Text mb={4} color="var(--color-text-muted)">
                Every {page.singular} with its jobs and when they last changed. Open one to see its jobs.
            </Text>
            <HStack mb={3} gap={3} wrap="wrap">
                <HStack flex="1" minW="240px" maxW="420px" gap={2}>
                    <LuSearch color="var(--color-text-muted)" />
                    <Input {...inputStyle} size="sm" placeholder={`Search the ${page.label.toLowerCase()}`} value={search}
                           onChange={(e) => setSearch(e.target.value)} aria-label={`Search the ${page.label.toLowerCase()}`} />
                </HStack>
                <Text fontSize="sm" color="var(--color-text-muted)">
                    {total} {total === 1 ? page.singular : page.label.toLowerCase()}
                </Text>
            </HStack>
            {isLoading && <Spinner />}
            {error && <Text color="var(--color-status-failed)">{(error as unknown as ApiError).message || String(error)}</Text>}
            {data && (
                <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" bg="var(--color-bg-card)" overflowX="auto">
                    <Table.Root size="sm">
                        <Table.Header>
                            <Table.Row bg="transparent">
                                {header('name', 'Name')}
                                {isGroups && <Table.ColumnHeader color="var(--color-text-muted)">Color</Table.ColumnHeader>}
                                {header('jobs', 'Jobs', 'end')}
                                {header('last', 'Last activity')}
                                <Table.ColumnHeader color="var(--color-text-muted)">First job</Table.ColumnHeader>
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {data.values.length === 0 && (
                                <Table.Row bg="transparent">
                                    <Table.Cell colSpan={isGroups ? 5 : 4} color="var(--color-text-muted)" fontStyle="italic">
                                        {query ? `No ${page.singular} matches "${query}".` : `No ${page.singular} yet.`}
                                    </Table.Cell>
                                </Table.Row>
                            )}
                            {data.values.map((v) => {
                                const activeColor = isGroups ? groupColorPalette(v.value, groupColors) : 'purple';
                                return (
                                <Table.Row key={v.value} bg="transparent" _hover={{ bg: 'var(--color-bg-hover)' }}>
                                    <Table.Cell>
                                        <Link to={page.detail(paths, v.value)}>
                                            {isGroups ? (
                                                <Badge size="sm" variant="subtle" colorPalette={activeColor}>
                                                    {v.value}
                                                </Badge>
                                            ) : (
                                                <Text color="var(--color-text)" fontWeight="medium" _hover={{ textDecoration: 'underline' }}>{v.value}</Text>
                                            )}
                                        </Link>
                                    </Table.Cell>
                                    {isGroups && (
                                        <Table.Cell>
                                            <HStack gap={1}>
                                                {GROUP_PALETTES.map((pal) => (
                                                    <button
                                                        key={pal}
                                                        type="button"
                                                        aria-label={`Set ${v.value} color to ${pal}`}
                                                        title={pal}
                                                        onClick={() => setGroupColor(v.value, pal)}
                                                        style={{
                                                            width: '14px',
                                                            height: '14px',
                                                            borderRadius: '9999px',
                                                            border: 'none',
                                                            padding: 0,
                                                            cursor: 'pointer',
                                                            backgroundColor: GROUP_SWATCH_HEX[pal],
                                                            outline: activeColor === pal ? '2px solid var(--color-text)' : 'none',
                                                            outlineOffset: '1px',
                                                            opacity: activeColor === pal ? 1 : 0.65,
                                                        }}
                                                    />
                                                ))}
                                            </HStack>
                                        </Table.Cell>
                                    )}
                                    <Table.Cell textAlign="end" color="var(--color-text)">{v.jobs}</Table.Cell>
                                    <Table.Cell color="var(--color-text)" title={when(v.last)}>{ago(v.last)}</Table.Cell>
                                    <Table.Cell color="var(--color-text-muted)">{when(v.first)}</Table.Cell>
                                </Table.Row>
                                );
                            })}
                        </Table.Body>
                    </Table.Root>
                </Box>
            )}
            {data && total > 0 && (
                <HStack mt={3} gap={2} justify="flex-end" wrap="wrap" color="var(--color-text-muted)" fontSize="sm">
                    <Text>rows</Text>
                    <NativeSelect.Root size="xs" w="70px">
                        <NativeSelect.Field {...inputStyle} value={size} onChange={(e) => update({ size: e.target.value, page: null })}>
                            {PAGE_SIZES.map((n) => <option key={n} value={n}>{n}</option>)}
                        </NativeSelect.Field>
                        <NativeSelect.Indicator />
                    </NativeSelect.Root>
                    <Text>
                        {index * size + 1}–{Math.min(total, (index + 1) * size)} of {total}
                    </Text>
                    <Button size="xs" variant="ghost" aria-label="Previous page" disabled={index === 0}
                            onClick={() => update({ page: index - 1 ? String(index - 1) : null })}>
                        <LuChevronLeft />
                    </Button>
                    <Text>page {index + 1} / {pages}</Text>
                    <Button size="xs" variant="ghost" aria-label="Next page" disabled={index + 1 >= pages}
                            onClick={() => update({ page: String(index + 1) })}>
                        <LuChevronRight />
                    </Button>
                </HStack>
            )}
        </Box>
    );
};

/** One experiment (or group): its jobs (the jobs page filtered on it), or their Overview (compared) */
export const OrganizerValueView: React.FC<{ organizer: keyof typeof ORGANIZER_PAGES }> = ({ organizer }) => {
    const { value = '' } = useParams();
    const page = ORGANIZER_PAGES[organizer];
    const paths = useBujangPaths();
    const [tab, setTab] = useCollectionTab();
    const Icon = page.icon;
    const title = <HStack gap={2} as="span"><Icon /> {value}</HStack>;
    const header = (
        <HStack mt={-3} gap={4} wrap="wrap">
            <CollectionTabs tab={tab} onTab={setTab} />
            <Link to={page.list(paths)}>
                <Text fontSize="sm" color="var(--color-text-muted)" _hover={{ textDecoration: 'underline' }}>
                    ← every {page.singular}
                </Text>
            </Link>
        </HStack>
    );
    if (tab === 'overview') {
        return <CollectionOverview organizer={organizer} value={value} title={title} pageTitle={value} header={header} />;
    }
    return (
        <JobsView
            key={`${organizer}:${value}`}
            filters={{ [organizer]: value }}
            pageTitle={value}
            title={title}
            header={header}
        />
    );
};
