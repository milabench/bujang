import React from 'react';
import { useNavigate } from 'react-router-dom';
import { useBujangPaths } from '../context';
import { NO_JOB_ID } from '../constants';
import { useQuery } from '@tanstack/react-query';
import { Box, Spinner, VStack, Text } from '@chakra-ui/react';
import { JobSubmissionForm } from './JobSubmit';
import {
    getSlurmTemplates,
    getSlurmProfiles,
    getSlurmJobs,
    getSlurmClusters,
} from '../api';

export const JobSubmitView: React.FC = () => {
    const navigate = useNavigate();
    const paths = useBujangPaths();

    const { data: templateNames } = useQuery<string[]>({
        queryKey: ['slurm-templates'],
        queryFn: getSlurmTemplates,
        refetchOnWindowFocus: false,
        staleTime: 600000,
    });

    const { data: profiles, isLoading: profilesLoading, error: profilesError } = useQuery({
        queryKey: ['slurm-profiles'],
        queryFn: getSlurmProfiles,
        refetchOnWindowFocus: false,
        // ssh profiles (data movers) only run as pipeline steps
        select: (ps) => ps.filter((p) => p.executor !== 'ssh'),
        staleTime: 300000,
    });

    const { data: activeJobs } = useQuery({
        queryKey: ['slurm-jobs'],
        queryFn: getSlurmJobs,
        refetchOnWindowFocus: false,
        staleTime: 30000,
    });

    const { data: clusters } = useQuery({
        queryKey: ['slurm-clusters'],
        queryFn: getSlurmClusters,
        refetchOnWindowFocus: false,
        staleTime: 600000,
    });

    if (profilesLoading && !profiles) {
        return (
            <Box display="flex" justifyContent="center" alignItems="center" height="80vh">
                <VStack gap={4}>
                    <Spinner size="xl" />
                    <Text color="var(--color-text-muted)">Loading...</Text>
                </VStack>
            </Box>
        );
    }

    return (
        <>
            {profilesError && (
                <Box
                    mx={4}
                    mt={3}
                    px={3}
                    py={2}
                    borderRadius="md"
                    fontSize="sm"
                    bg="var(--color-log-stderr-bg)"
                    color="var(--color-log-stderr-text)"
                    border="1px solid var(--color-status-failed)"
                >
                    Could not load profiles: {profilesError instanceof Error ? profilesError.message : String(profilesError)}
                </Box>
            )}
            <JobSubmissionForm
                templates={templateNames || []}
                profiles={profiles || []}
                clusters={clusters || []}
                activeJobs={activeJobs || []}
                onClose={() => navigate(paths.jobs())}
                // open the logs of the new job; the page finds its Slurm id when the submission did not show it
                onSubmitted={(result) => navigate(result.jr_job_id ? paths.jobLogs(result.job_id || NO_JOB_ID, result.jr_job_id) : paths.jobs())}
                syncUrl
            />
        </>
    );
};
