import React from 'react';
import { Badge, Box, Card, Heading, HStack, Link, Table, Text } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { LuDownload, LuExternalLink, LuFileText } from 'react-icons/lu';
import { getJobArtifacts, jobArtifactUrl } from '../api';
import type { ApiError, JobArtifacts } from '../types';

export const formatSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let value = bytes / 1024;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit += 1;
    }
    return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
};

/**
 * The reports and other files of a job's results/ and output/ folders, delivered by the server:
 * an HTML report opens in a new tab (its images and scripts load next to it), the rest downloads.
 * Nothing is shown when the job has none.
 */
export const JobArtifactsCard: React.FC<{ jrJobId: string }> = ({ jrJobId }) => {
    const { data, error } = useQuery<JobArtifacts, ApiError>({
        queryKey: ['bujang-job-artifacts', jrJobId],
        queryFn: () => getJobArtifacts(jrJobId),
        staleTime: 30_000,
        retry: false,
    });
    if (error || !data || data.files.length === 0) return null;

    return (
        <Card.Root bg="var(--color-bg-card)" border="1px solid" borderColor="var(--color-border)">
            <Card.Header pb={0}>
                <HStack justify="space-between" flexWrap="wrap" gap={2}>
                    <Heading size="md">Reports & artifacts</Heading>
                    <Text fontSize="xs" color="var(--color-text-muted)">
                        {data.folders.map((f) => `${f}/`).join(', ')} of the job folder
                        {data.sandboxed ? ' · reports run sandboxed' : ''}
                        {data.truncated ? ' · first files only' : ''}
                    </Text>
                </HStack>
            </Card.Header>
            <Card.Body>
                <Table.Root size="sm" variant="line">
                    <Table.Body>
                        {data.files.map((file) => {
                            const url = jobArtifactUrl(jrJobId, file.path);
                            return (
                                <Table.Row key={file.path} borderColor="var(--color-border)">
                                    <Table.Cell borderColor="var(--color-border)">
                                        <HStack gap={2}>
                                            {file.report && <LuFileText />}
                                            <Link
                                                href={url}
                                                target="_blank"
                                                rel="noopener noreferrer"
                                                fontFamily="mono"
                                                fontSize="sm"
                                                color="var(--color-primary)"
                                                {...(file.report ? {} : { download: file.path.split('/').pop() })}
                                            >
                                                {file.path}
                                            </Link>
                                            {file.report && <Badge size="sm" colorPalette="blue">report</Badge>}
                                        </HStack>
                                    </Table.Cell>
                                    <Table.Cell borderColor="var(--color-border)" color="var(--color-text-muted)" fontSize="xs" whiteSpace="nowrap">
                                        {formatSize(file.size)}
                                    </Table.Cell>
                                    <Table.Cell borderColor="var(--color-border)" color="var(--color-text-muted)" fontSize="xs" whiteSpace="nowrap">
                                        {new Date(file.mtime * 1000).toLocaleString()}
                                    </Table.Cell>
                                    <Table.Cell borderColor="var(--color-border)" textAlign="end">
                                        <Box as="span" color="var(--color-text-muted)" title={file.report ? 'Open in a new tab' : 'Download'}>
                                            {file.report ? <LuExternalLink /> : <LuDownload />}
                                        </Box>
                                    </Table.Cell>
                                </Table.Row>
                            );
                        })}
                    </Table.Body>
                </Table.Root>
            </Card.Body>
        </Card.Root>
    );
};
