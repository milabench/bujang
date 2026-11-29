import React, { useEffect, useState, useMemo, useCallback } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { useBujang } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';
import { Tooltip } from '../components/tooltip';
import {
    Box,
    Heading,
    Text,
    VStack,
    HStack,
    Button,
    Card,
    Spinner,
    Alert,
    Badge,
    Flex,
    Dialog,
    Input,
    Wrap,
    WrapItem,
    Field,
} from '@chakra-ui/react';
import { toaster } from '../toast';
import { LuArrowLeft, LuRefreshCw, LuX, LuDownload, LuInfo, LuExternalLink, LuClock, LuPencil } from 'react-icons/lu';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getSlurmJobStdoutFull, getSlurmJobStderrFull, getSlurmJobStdoutSize, getSlurmJobStderrSize, getSlurmJobStatusSimple, getSshJobStatus, getSlurmJobAccounting, rerunSlurmJob, cancelSlurmJob, saveSlurmJob, getSlurmJobInfo, getSlurmJobCluster, getSlurmClusterStatus, earlySyncJob, getSlurmJobScript, getSlurmTemplates, getSlurmProfiles } from '../api';
import { JobSubmissionForm } from './JobSubmit';
import type { JobSubmissionInitialData } from './JobSubmit';
import { LogDisplay } from './LogDisplay';
import { NO_JOB_ID } from '../constants';
import type { SlurmJobDetail, ApiError } from '../types';

type JobLogsViewProps = Record<string, never>;

const getStatusColor = (status: string) => {
    switch (status?.toLowerCase()) {
        case 'running':
        case 'r':
            return 'green';
        case 'pending':
        case 'pd':
            return 'yellow';
        case 'completed':
        case 'cd':
            return 'blue';
        case 'failed':
        case 'f':
            return 'red';
        case 'cancelled':
        case 'ca':
            return 'gray';
        default:
            return 'gray';
    }
};

function isStateTerminal(state: string) {
    return [
        "COMPLETED",
        "FAILED",
        "CANCELLED",
        "TIMEOUT",
        "NODE_FAIL",
        "OUT_OF_MEMORY"
    ].includes(state?.toUpperCase());
}

export const JobLogsView: React.FC<JobLogsViewProps> = () => {
    const params = useParams<{ slurmJobId: string; jrJobId: string }>();
    const params_SlurmJobId = params["slurmJobId"];
    const jrJobId = params["jrJobId"];

    const [slurmJobId, setSlurmJobId] = useState(params_SlurmJobId);
    const [jobStatus, setJobStatus] = useState<string | null>(null);
    const [isJobTerminal, setIsJobTerminal] = useState(false);
    const [shouldPoll, setShouldPoll] = useState(true);
    const [countdown, setCountdown] = useState(30);
    const [realtimeUpdateTrigger, setRealtimeUpdateTrigger] = useState(0);

    // Keep slurmJobId in sync with URL parameters (important for rerun navigation)
    useEffect(() => {
        if (params_SlurmJobId !== slurmJobId) {
            console.log('URL parameter changed, updating slurmJobId from', slurmJobId, 'to', params_SlurmJobId);
            // eslint-disable-next-line react-hooks/set-state-in-effect -- resets several state slots (job status, polling, realtime trigger) together in response to route navigation, not a pure derivation of a single value.
            setSlurmJobId(params_SlurmJobId);
            // Reset state when navigating to a new job
            setJobStatus(null);
            setIsJobTerminal(false);
            setShouldPoll(true);
            setRealtimeUpdateTrigger(0);
        }
    }, [params_SlurmJobId, slurmJobId]);

    usePageTitle(`Job Logs - ${slurmJobId || 'Unknown'}`);

    const navigate = useNavigate();
    const { paths, pushJobData } = useBujang();
    const queryClient = useQueryClient();

    // Rerun state
    const [isRerunning, setIsRerunning] = useState(false);

    // Cancel state
    const [isCancelling, setIsCancelling] = useState(false);

    // Save job state
    const [isSaving, setIsSaving] = useState(false);
    const [commitMessage, setCommitMessage] = useState('');
    const [commitMessageError, setCommitMessageError] = useState('');
    const [isSaveModalOpen, setIsSaveModalOpen] = useState(false);
    const onSaveModalOpen = () => setIsSaveModalOpen(true);
    const onSaveModalClose = () => setIsSaveModalOpen(false);

    // Push data state
    const [isPushing, setIsPushing] = useState(false);

    // Early sync state
    const [isEarlySync, setIsEarlySync] = useState(false);

    // Edit & Resubmit state
    const [isEditModalOpen, setIsEditModalOpen] = useState(false);
    const [editInitialData, setEditInitialData] = useState<JobSubmissionInitialData | undefined>(undefined);
    const [isLoadingEditData, setIsLoadingEditData] = useState(false);

    // Helper function to format file size
    const formatFileSize = (bytes: number): string => {
        if (bytes === 0) return '0 B';
        const k = 1024;
        const sizes = ['B', 'KB', 'MB', 'GB'];
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
    };

    // Primary job status query - this is our main data source
    const {
        data: jobStatusData,
        isLoading: statusLoading,
        error: statusError,
        refetch: refetchStatus
    } = useQuery({
        queryKey: ['slurm-job-status-simple', jrJobId, slurmJobId],
        queryFn: () => {
            if (!jrJobId) {
                throw new Error('Missing job IDs');
            }
            // no slurm job id: a pipeline step running over ssh (data mover), its state is in its job folder
            if (!slurmJobId || slurmJobId === '-') {
                return getSshJobStatus(jrJobId);
            }
            return getSlurmJobStatusSimple(jrJobId, slurmJobId);
        },
        enabled: !!jrJobId && shouldPoll,
        refetchInterval: shouldPoll ? 30000 : false, // Refresh every 30 seconds when polling
        refetchIntervalInBackground: true,
        staleTime: 5000, // Consider data fresh for 5 seconds to avoid excessive requests
    });

    // Update local state when job status changes
    useEffect(() => {
        if (jobStatusData?.status) {
            const newStatus = jobStatusData.status;
            const wasTerminal = isJobTerminal;
            const nowTerminal = isStateTerminal(newStatus);

            // eslint-disable-next-line react-hooks/set-state-in-effect -- synchronizes local state with data arriving asynchronously from the polling useQuery above.
            setJobStatus(newStatus);
            setIsJobTerminal(nowTerminal);

            // Only trigger final log refresh if job just became terminal (transition from non-terminal to terminal)
            // Don't trigger if job was already terminal or if this is the first status load
            if (!wasTerminal && nowTerminal && jobStatus !== null) {
                setShouldPoll(false);
                toaster.create({
                    title: 'Job Finished',
                    description: `Job status changed to ${newStatus}. Logs will perform final refresh in 2 seconds.`,
                    type: 'info',
                    duration: 5000,
                });

                // Trigger final log refresh after 2 seconds
                setTimeout(() => {
                    queryClient.invalidateQueries({ queryKey: ['slurm-job-logs'] });
                }, 2000);
            } else if (nowTerminal) {
                // Job is already terminal, just stop polling without final refresh
                setShouldPoll(false);
            }
        }
    }, [jobStatusData, isJobTerminal, jobStatus, queryClient]);

    // Cluster the job was submitted to, it never changes
    const { data: jobClusterData } = useQuery({
        queryKey: ['slurm-job-cluster', jrJobId],
        queryFn: () => getSlurmJobCluster(jrJobId!),
        enabled: !!jrJobId,
        staleTime: Infinity,
    });

    // Backup job info query for additional details (non-polling)
    const {
        data: jobInfoData,
        isLoading: jobInfoLoading,
    } = useQuery({
        queryKey: ['slurm-job-info', jrJobId, slurmJobId],
        queryFn: () => {
            const useJobId = slurmJobId && slurmJobId !== '-' ? slurmJobId : undefined;
            return getSlurmJobInfo(jrJobId!, useJobId);
        },
        enabled: !!jrJobId && !!jobStatus, // Only load after we have status
        staleTime: 60 * 1000, // Cache for 60 seconds
    });

    // Cluster status query to show stale badge when offline
    const { data: clusterStatus } = useQuery({
        queryKey: ['slurm-cluster-status'],
        queryFn: getSlurmClusterStatus,
        refetchOnWindowFocus: false,
        staleTime: 30000,
        refetchInterval: 60000,
        retry: false,
    });

    // Accounting data query - only fetch when job is terminal for accurate duration
    const { data: accountingData } = useQuery({
        queryKey: ['slurm-job-accounting', jrJobId, slurmJobId],
        queryFn: () => {
            if (!jrJobId || !slurmJobId || slurmJobId === '-') {
                throw new Error('Missing job IDs');
            }
            return getSlurmJobAccounting(jrJobId, slurmJobId);
        },
        enabled: !!jrJobId && !!slurmJobId && slurmJobId !== '-' && isJobTerminal,
        staleTime: 300000, // Cache for 5 minutes since accounting data doesn't change
        refetchOnWindowFocus: false,
    });

    // Helper function to check if job can be cancelled (only running or pending jobs)
    const canCancelJob = (status: string | null) => {
        if (!status) return false;
        const lowerStatus = status.toLowerCase();
        return lowerStatus === 'running' || lowerStatus === 'pending' || lowerStatus === 'r' || lowerStatus === 'pd';
    };

    // Helper function to format elapsed seconds to duration string
    const formatElapsedSeconds = (seconds: number): string => {
        const days = Math.floor(seconds / 86400);
        const hours = Math.floor((seconds % 86400) / 3600);
        const minutes = Math.floor((seconds % 3600) / 60);
        const remainingSeconds = seconds % 60;

        if (days > 0) {
            return `${days}-${hours.toString().padStart(2, '0')}:${minutes.toString().padStart(2, '0')}:${remainingSeconds.toString().padStart(2, '0')}`;
        } else {
            return `${hours.toString().padStart(2, '0')}:${minutes.toString().padStart(2, '0')}:${remainingSeconds.toString().padStart(2, '0')}`;
        }
    };

    // Helper function to get job duration (uses realtimeUpdateTrigger for real-time updates)
    const getJobDuration = useCallback((jobData: SlurmJobDetail | undefined) => {
        if (!jobData) return 'Unknown';

        // For terminal jobs, prioritize accounting data elapsed time if available
        if (isJobTerminal && accountingData?.time?.elapsed) {
            return formatElapsedSeconds(accountingData.time.elapsed);
        }

        // If job has explicit elapsed time, use it
        if (jobData.elapsed) {
            return jobData.elapsed;
        }

        // Calculate duration from timestamps (real-time for running jobs)
        const currentTime = Math.floor(Date.now() / 1000);

        // Check if job has started
        if (jobData.start_time?.set && jobData.start_time.number > 0) {
            const startTime = jobData.start_time.number;
            let endTime = currentTime;

            // For finished jobs, use end_time if available
            if (isJobTerminal && jobData.end_time?.set && jobData.end_time.number > 0) {
                endTime = jobData.end_time.number;
            }
            // For running jobs, use current time for real-time updates
            // (realtimeUpdateTrigger ensures this recalculates every second)

            const durationSeconds = endTime - startTime;
            return formatElapsedSeconds(durationSeconds);
        }

        // Check job state for pending jobs
        if (jobStatus?.toLowerCase() === 'pending' || jobStatus?.toLowerCase() === 'pd') {
            return 'Pending (not started)';
        }

        // If job has a time field, use it as fallback
        if (jobData.time) {
            return jobData.time;
        }

        return 'Not started';
    }, [isJobTerminal, accountingData, jobStatus]);

    // Memoized job duration that updates in real-time for running jobs
    const currentJobDuration = useMemo(() => {
        return getJobDuration(jobInfoData);
        // eslint-disable-next-line react-hooks/exhaustive-deps -- realtimeUpdateTrigger is not read in the body, but it is intentionally kept as a dependency: it ticks every second (see the timer effect below) purely to force this memo to recompute so the duration reflects the current wall-clock time.
    }, [jobInfoData, getJobDuration, realtimeUpdateTrigger]);

    // Countdown timer effect
    useEffect(() => {
        if (!shouldPoll) {
            // eslint-disable-next-line react-hooks/set-state-in-effect -- part of the timer-subscription effect below (resets the countdown shown by the interval); not a pure render-time derivation.
            setCountdown(0);
            return;
        }

        const timer = setInterval(() => {
            setCountdown((prev) => {
                if (prev <= 1) {
                    return 30; // Reset to 30 seconds
                }
                return prev - 1;
            });
        }, 1000);

        return () => clearInterval(timer);
    }, [shouldPoll]);

    // Real-time duration timer for running jobs
    useEffect(() => {
        // Only update for running jobs (not pending, not terminal)
        const isRunning = jobStatus && !isJobTerminal &&
            !['pending', 'pd'].includes(jobStatus.toLowerCase());

        if (!isRunning) {
            return;
        }

        const timer = setInterval(() => {
            setRealtimeUpdateTrigger(prev => prev + 1);
        }, 1000);

        return () => clearInterval(timer);
    }, [jobStatus, isJobTerminal]);

    const handleBack = () => {
        navigate(-1);
    };

    const handleRefresh = () => {
        refetchStatus();
        queryClient.invalidateQueries({ queryKey: ['slurm-job-logs'] });
        queryClient.invalidateQueries({ queryKey: ['slurm-cluster-status'] });
        setCountdown(30);
        toaster.create({
            title: 'Status Refreshed',
            description: 'Job status and logs have been refreshed.',
            type: 'success',
            duration: 2000,
        });
    };

    const handleRerun = async () => {
        if (!jrJobId) return;

        setIsRerunning(true);
        try {
            const result = await rerunSlurmJob(jrJobId);

            if (result.success) {
                toaster.create({
                    title: 'Job Rerun Successfully',
                    description: `New job submitted with ID: ${result.job_id}. Job runner ID: ${result.jr_job_id}`,
                    type: 'success',
                    duration: 5000,
                });

                // Invalidate old queries to ensure fresh data for the new job
                queryClient.invalidateQueries({ queryKey: ['slurm-job-status-simple'] });
                queryClient.invalidateQueries({ queryKey: ['slurm-job-info'] });

                // Navigate to the new job logs after a short delay
                setTimeout(() => {
                    navigate(paths.jobLogs(result.job_id || NO_JOB_ID, result.jr_job_id || NO_JOB_ID));
                }, 2000);
            } else {
                toaster.create({
                    title: 'Rerun Failed',
                    description: result.error || 'Failed to rerun job',
                    type: 'error',
                    duration: 5000,
                });
            }
        } catch (error) {
            toaster.create({
                title: 'Rerun Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsRerunning(false);
        }
    };

    const handleCancel = async () => {
        if (!slurmJobId || slurmJobId === '-') {
            toaster.create({
                title: 'Cannot Cancel Job',
                description: 'No Slurm job ID available for cancellation',
                type: 'error',
                duration: 3000,
            });
            return;
        }

        setIsCancelling(true);
        try {
            const result = await cancelSlurmJob(slurmJobId);

            if (result.success) {
                toaster.create({
                    title: 'Job Cancelled Successfully',
                    description: result.message || `Job ${slurmJobId} has been cancelled`,
                    type: 'success',
                    duration: 5000,
                });

                // Refresh status to show updated state
                refetchStatus();
            } else {
                toaster.create({
                    title: 'Cancel Failed',
                    description: result.error || 'Failed to cancel job',
                    type: 'error',
                    duration: 5000,
                });
            }
        } catch (error) {
            toaster.create({
                title: 'Cancel Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsCancelling(false);
        }
    };

    const handleSaveClick = () => {
        setCommitMessage('');
        setCommitMessageError('');
        onSaveModalOpen();
    };

    const handleSave = async () => {
        if (!jrJobId) return;

        // Validate commit message
        if (!commitMessage.trim()) {
            setCommitMessageError('Commit message is required');
            return;
        }

        setIsSaving(true);
        try {
            const result = await saveSlurmJob(jrJobId, commitMessage.trim());

            // Since the API returns an empty object on success, we check for the absence of error
            if (!result.error) {
                toaster.create({
                    title: 'Job Saved Successfully',
                    description: `Job ${jrJobId} has been saved with commit message: "${commitMessage.trim()}"`,
                    type: 'success',
                    duration: 5000,
                });

                onSaveModalClose();
                setCommitMessage('');
            } else {
                toaster.create({
                    title: 'Save Failed',
                    description: result.error || 'Failed to save job',
                    type: 'error',
                    duration: 5000,
                });
            }
        } catch (error) {
            toaster.create({
                title: 'Save Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsSaving(false);
        }
    };

    const handlePushData = async () => {
        if (!jrJobId || !pushJobData) return;

        setIsPushing(true);
        try {
            const result = await pushJobData(jrJobId);

            if (result.status === 'OK') {
                toaster.create({
                    title: 'Data Pushed Successfully',
                    description: `Job data for ${jrJobId} has been pushed successfully.`,
                    type: 'success',
                    duration: 5000,
                });
            } else {
                toaster.create({
                    title: 'Push Failed',
                    description: 'Failed to push job data',
                    type: 'error',
                    duration: 5000,
                });
            }
        } catch (error) {
            toaster.create({
                title: 'Push Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsPushing(false);
        }
    };

    const handleEarlySync = async () => {
        if (!jrJobId || !slurmJobId || slurmJobId === '-') {
            toaster.create({
                title: 'Cannot Sync',
                description: 'Job ID or Slurm Job ID is missing',
                type: 'error',
                duration: 3000,
            });
            return;
        }

        setIsEarlySync(true);
        try {
            const result = await earlySyncJob(jrJobId, slurmJobId);

            if (result.status === 'ok') {
                toaster.create({
                    title: 'Early Sync Successful',
                    description: 'Job results have been synced early from the compute node.',
                    type: 'success',
                    duration: 5000,
                });

                // Refresh the logs after sync
                queryClient.invalidateQueries({ queryKey: ['slurm-job-logs'] });
            } else {
                toaster.create({
                    title: 'Early Sync Failed',
                    description: 'Could not sync job results early. Job may not be running or compute node unavailable.',
                    type: 'warning',
                    duration: 5000,
                });
            }
        } catch (error) {
            toaster.create({
                title: 'Early Sync Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsEarlySync(false);
        }
    };

    // Lazy-loaded templates & profiles for the edit modal
    const { data: templateNames } = useQuery<string[]>({
        queryKey: ['slurm-templates'],
        queryFn: getSlurmTemplates,
        enabled: isEditModalOpen,
        refetchOnWindowFocus: false,
        staleTime: 600000,
    });

    const { data: profiles } = useQuery({
        queryKey: ['slurm-profiles'],
        queryFn: getSlurmProfiles,
        enabled: isEditModalOpen,
        // ssh profiles (data movers) only run as pipeline steps
        select: (ps) => ps.filter((p) => p.executor !== 'ssh'),
        refetchOnWindowFocus: false,
        staleTime: 300000,
    });

    const handleEditResubmit = async () => {
        if (!jrJobId) return;

        setIsLoadingEditData(true);
        try {
            const data = await getSlurmJobScript(jrJobId);
            if (data.error) {
                toaster.create({
                    title: 'Failed to Load Job Data',
                    description: data.error,
                    type: 'error',
                    duration: 5000,
                });
                return;
            }
            setEditInitialData({
                script: data.script,
                job_name: data.job_name,
                sbatch_args: data.sbatch_args,
            });
            setIsEditModalOpen(true);
        } catch (error) {
            toaster.create({
                title: 'Failed to Load Job Data',
                description: (error as ApiError).message || 'Could not retrieve job script data',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsLoadingEditData(false);
        }
    };

    const handleEditModalClose = () => {
        setIsEditModalOpen(false);
        setEditInitialData(undefined);
    };

    if (!jrJobId) {
        return (
            <Box p={6}>
                <Alert.Root status="error">
                    <Alert.Indicator />
                    <Alert.Content>
                        <Alert.Title>Invalid Job ID</Alert.Title>
                        <Alert.Description>
                            No JR job ID provided in the URL.
                        </Alert.Description>
                    </Alert.Content>
                </Alert.Root>
            </Box>
        );
    }

    return (
        <Box p={6} className="job-logs-view" h="100%" display="flex" flexDirection="column">
            <VStack align="stretch" gap={3} h="100%" flex="1" minH={0}>
                {/* Header */}
                <HStack justify="space-between">
                    <HStack gap={3}>
                        <Heading size="lg" mb={2}>Job Logs</Heading>
                        {clusterStatus?.status === 'offline' && (
                            <Tooltip
                                content={`Logs may be stale - cluster is offline${clusterStatus.reason ? `: ${clusterStatus.reason}` : ''}`}
                            >
                                <Badge
                                    colorScheme="orange"
                                    variant="solid"
                                    fontSize="sm"
                                    px={3}
                                    py={1}
                                    borderRadius="full"
                                    cursor="help"
                                >
                                    Stale Data
                                </Badge>
                            </Tooltip>
                        )}
                    </HStack>
                    <HStack gap={3}>
                        <Button
                            variant="outline"
                            onClick={handleRefresh}
                            loading={statusLoading}
                        >
                            <LuRefreshCw />
                            Refresh Now
                        </Button>
                        <HStack gap={0}>
                            <Button
                                variant="outline"
                                colorScheme="green"
                                onClick={handleRerun}
                                loading={isRerunning}
                                borderRightRadius={0}
                            >
                                <LuRefreshCw />
                                Rerun Job
                            </Button>
                            <Button
                                variant="outline"
                                colorScheme="green"
                                onClick={handleEditResubmit}
                                loading={isLoadingEditData}
                                borderLeftRadius={0}
                                borderLeft="none"
                                px={2}
                                title="Edit job before resubmitting"
                            >
                                <LuPencil />
                            </Button>
                        </HStack>
                        <Button
                            variant="outline"
                            colorScheme="orange"
                            onClick={handleEarlySync}
                            loading={isEarlySync}
                            disabled={!slurmJobId || slurmJobId === '-' || isJobTerminal}
                        >
                            <LuClock />
                            Early Sync
                        </Button>
                        {pushJobData && (
                            <Button
                                variant="outline"
                                colorScheme="blue"
                                onClick={handlePushData}
                                loading={isPushing}
                                disabled={!isJobTerminal}
                            >   <LuExternalLink />
                                Push Data
                            </Button>
                        )}
                        {canCancelJob(jobStatus) && (
                            <Button
                                variant="outline"
                                colorScheme="red"
                                onClick={handleCancel}
                                loading={isCancelling}
                            >
                                <LuX />
                                Cancel Job
                            </Button>
                        )}
                        <Button
                            variant="outline"
                            colorScheme="purple"
                            onClick={handleSaveClick}
                            loading={isSaving}
                        >
                            <LuDownload />
                            Save Job
                        </Button>
                        <Button
                            asChild
                            variant="outline"
                            colorScheme="blue"
                            disabled={!slurmJobId || slurmJobId === '-'}
                        >
                            <Link to={paths.jobDetails(slurmJobId || NO_JOB_ID, jrJobId || NO_JOB_ID)}>
                                <HStack gap={2} as="span">
                                    <LuInfo />
                                    <Text>Job Details</Text>
                                </HStack>
                            </Link>
                        </Button>
                        <Button onClick={handleBack} variant="ghost">
                            <LuArrowLeft />
                            Back
                        </Button>
                    </HStack>
                </HStack>

                {/* Job Quick Info */}
                <Card.Root bg="var(--color-bg-card)" padding="10px" border="1px solid" borderColor="var(--color-border)">
                    <Card.Body>
                        <Wrap gap={4} rowGap={2} align="center">
                            {jobClusterData?.cluster && (
                                <WrapItem>
                                    <Badge colorPalette="blue" title={jobClusterData.login}>
                                        {jobClusterData.cluster}
                                    </Badge>
                                </WrapItem>
                            )}
                            <WrapItem>
                                <Text fontSize="sm" color="var(--color-text)">
                                    <strong>ID:</strong> {jrJobId}
                                </Text>
                            </WrapItem>
                            {slurmJobId && (
                                <WrapItem>
                                    <Text fontSize="sm" color="var(--color-text)">
                                        <strong>Slurm Job ID:</strong> {slurmJobId}
                                    </Text>
                                </WrapItem>
                            )}
                            <WrapItem>
                                <Text fontSize="sm" color="var(--color-text)">
                                    <strong>Job Duration:</strong> {
                                        jobInfoLoading
                                            ? <><Spinner size="xs" mr={1} />Loading...</>
                                            : currentJobDuration
                                    }
                                </Text>
                            </WrapItem>

                            {/* Additional job details from job data */}
                            {jobInfoData?.gres_detail && (
                                <WrapItem>
                                    <Text fontSize="sm" color="var(--color-text)">
                                        <strong>GRES:</strong> {jobInfoData.gres_detail}
                                    </Text>
                                </WrapItem>
                            )}
                            {jobInfoData?.cpus?.number && (
                                <WrapItem>
                                    <Text fontSize="sm" color="var(--color-text)">
                                        <strong>CPUs:</strong> {jobInfoData.cpus.number}
                                    </Text>
                                </WrapItem>
                            )}
                            {jobInfoData?.job_resources?.allocated_nodes?.[0]?.memory_allocated && (
                                <WrapItem>
                                    <Text fontSize="sm" color="var(--color-text)">
                                        <strong>RAM:</strong> {Math.round(jobInfoData.job_resources.allocated_nodes[0].memory_allocated / 1024)} GB
                                    </Text>
                                </WrapItem>
                            )}
                            {jobInfoData?.nodes && (
                                <WrapItem>
                                    <Text fontSize="sm" color="var(--color-text)">
                                        <strong>Nodes:</strong> {jobInfoData.nodes}
                                    </Text>
                                </WrapItem>
                            )}

                            {jobStatus && (
                                <WrapItem>
                                    <Badge colorScheme={getStatusColor(jobStatus)}>
                                        {jobStatus}
                                    </Badge>
                                </WrapItem>
                            )}
                            {statusLoading && (
                                <WrapItem>
                                    <Badge colorScheme="gray">
                                        <Spinner size="xs" mr={1} />
                                        Checking Status...
                                    </Badge>
                                </WrapItem>
                            )}
                            {statusError && (
                                <WrapItem>
                                    <Badge colorScheme="red">
                                        Status Error
                                    </Badge>
                                </WrapItem>
                            )}
                            {shouldPoll && countdown > 0 && (
                                <WrapItem>
                                    <Text fontSize="xs" color="var(--color-text-muted)">
                                        Next refresh in {countdown}s
                                    </Text>
                                </WrapItem>
                            )}
                        </Wrap>
                    </Card.Body>
                </Card.Root>

                {/* Logs Display - the logs are local files, show them even when the status could not be fetched */}
                {(jobStatus || !statusLoading) && (
                    <Flex gap={6} direction={{ base: 'column', lg: 'row' }} className="log-holder" flex="1" minH={0} display="flex">
                        <LogDisplay
                            logType="stdout"
                            jrJobId={jrJobId!}
                            isJobFinished={isJobTerminal}
                            formatFileSize={formatFileSize}
                            fetchLogData={getSlurmJobStdoutFull}
                            getSlurmJobLogSize={getSlurmJobStdoutSize}
                        />

                        <LogDisplay
                            logType="stderr"
                            jrJobId={jrJobId!}
                            isJobFinished={isJobTerminal}
                            formatFileSize={formatFileSize}
                            fetchLogData={getSlurmJobStderrFull}
                            getSlurmJobLogSize={getSlurmJobStderrSize}
                        />
                    </Flex>
                )}

                {/* Loading state for logs */}
                {!jobStatus && statusLoading && (
                    <Card.Root bg="var(--color-bg-card)" border="1px solid" borderColor="var(--color-border)" flex="1">
                        <Card.Body>
                            <VStack gap={4} justify="center" h="100%">
                                <Spinner size="xl" />
                                <Text>Loading job status...</Text>
                            </VStack>
                        </Card.Body>
                    </Card.Root>
                )}

                {/* Error state */}
                {statusError && !jobStatus && (
                    <Alert.Root status="error">
                        <Alert.Indicator />
                        <Alert.Content>
                            <Alert.Title>Failed to load job status</Alert.Title>
                            <Alert.Description>
                                {statusError?.message || 'Unknown error occurred'}
                            </Alert.Description>
                        </Alert.Content>
                    </Alert.Root>
                )}
            </VStack>

            {/* Save Job Modal */}
            <Dialog.Root open={isSaveModalOpen} onOpenChange={(details) => setIsSaveModalOpen(details.open)}>
                <Dialog.Backdrop />
                <Dialog.Positioner>
                    <Dialog.Content>
                        <Dialog.Header>
                            <Dialog.Title>Save Job</Dialog.Title>
                            <Dialog.CloseTrigger />
                        </Dialog.Header>
                        <Dialog.Body>
                            <VStack align="stretch" gap={4}>
                                <Field.Root invalid={!!commitMessageError}>
                                    <Field.Label>Commit Message</Field.Label>
                                    <Input
                                        value={commitMessage}
                                        onChange={(e) => setCommitMessage(e.target.value)}
                                        placeholder="Enter a commit message for this job"
                                        onKeyDown={(e) => {
                                            if (e.key === 'Enter' && !isSaving && commitMessage.trim()) {
                                                handleSave();
                                            }
                                        }}
                                    />
                                    <Field.ErrorText>{commitMessageError}</Field.ErrorText>
                                </Field.Root>
                            </VStack>
                        </Dialog.Body>
                        <Dialog.Footer>
                            <Button variant="outline" mr={3} onClick={onSaveModalClose}>
                                Cancel
                            </Button>
                            <Button colorScheme="blue" onClick={handleSave} loading={isSaving}>
                                Save Job
                            </Button>
                        </Dialog.Footer>
                    </Dialog.Content>
                </Dialog.Positioner>
            </Dialog.Root>

            {/* Edit & Resubmit Modal */}
            <Dialog.Root
                open={isEditModalOpen}
                onOpenChange={(details) => {
                    if (!details.open) handleEditModalClose();
                }}
                size="cover"
            >
                <Dialog.Backdrop />
                <Dialog.Positioner>
                    <Dialog.Content maxW="95vw" maxH="95vh" overflow="hidden" display="flex" flexDirection="column">
                        <Dialog.Header>
                            <Dialog.Title>Edit & Resubmit Job</Dialog.Title>
                            <Dialog.CloseTrigger />
                        </Dialog.Header>
                        <Dialog.Body flex="1" overflow="auto" p={0}>
                            <JobSubmissionForm
                                templates={templateNames}
                                profiles={profiles || []}
                                activeJobs={[]}
                                onClose={handleEditModalClose}
                                initialData={editInitialData}
                            />
                        </Dialog.Body>
                    </Dialog.Content>
                </Dialog.Positioner>
            </Dialog.Root>
        </Box>
    );
};