import React, { useEffect, useState, useMemo, useCallback } from 'react';
import { useParams, useNavigate, Link, useSearchParams } from 'react-router-dom';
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
    Wrap,
    WrapItem,
    SegmentGroup,
    Input,
} from '@chakra-ui/react';
import { toaster } from '../toast';
import { LuArrowLeft, LuRefreshCw, LuX, LuInfo, LuClock, LuPencil, LuTimer, LuPlay, LuRepeat, LuTrash2, LuArrowUpDown } from 'react-icons/lu';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getSlurmJobStdoutFull, getSlurmJobStderrFull, getSlurmJobStdoutSize, getSlurmJobStderrSize, getSlurmJobStatusSimple, getSshJobStatus, getSlurmJobAccounting, rerunSlurmJob, cancelSlurmJob, releaseSlurmJob, setSlurmJobPriority, getSlurmJobInfo, getSlurmJobCluster, getSlurmClusterStatus, earlySyncJob, refreshJob, deleteJobFolder, getSlurmJobScript, getSlurmTemplates, getSlurmProfiles, getSlurmClusters } from '../api';
import { JobSubmissionForm } from './JobSubmit';
import type { JobSubmissionInitialData } from './JobSubmit';
import { LogDisplay } from './LogDisplay';
import { JobDataOverview } from './JobDataOverview';
import { JobGroupsButton } from './JobMarks';
import { NO_JOB_ID } from '../constants';
import type { SlurmJobDetail, ApiError } from '../types';
import { statusPalette } from '../jobStatus';
import { BujangSlot, ExtensionBoundary, useBujangExtensions } from '../extensions';

type JobLogsViewProps = Record<string, never>;
/** logs, overview, or the id of an extension's tab */
type JobLogsTab = string;

// Seconds before a failed automatic early sync is tried again (a failure can be immediate)
const AUTO_SYNC_RETRY = 5;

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

    // [Overview | Logs | ...]: Overview is the default tab; kept in the URL (?tab=logs) so the view can be linked
    const [searchParams, setSearchParams] = useSearchParams();
    const { jobTabs } = useBujangExtensions();
    const requestedTab = searchParams.get('tab');
    const activeTab: JobLogsTab = requestedTab === 'logs' || jobTabs.some((t) => t.id === requestedTab) ? requestedTab! : 'overview';
    const extensionTab = jobTabs.find((t) => t.id === activeTab);
    const setActiveTab = (tab: string) => {
        setSearchParams((params) => {
            const next = new URLSearchParams(params);
            if (tab !== 'overview') next.set('tab', tab);
            else next.delete('tab');
            return next;
        }, { replace: true });
    };

    const navigate = useNavigate();
    const { paths } = useBujang();
    const queryClient = useQueryClient();

    // Rerun state
    const [isRerunning, setIsRerunning] = useState(false);

    // Cancel state
    const [isCancelling, setIsCancelling] = useState(false);

    // Early sync state
    const [isEarlySync, setIsEarlySync] = useState(false);
    // the job synced automatically: off when the page moves to another job
    const [autoSyncJob, setAutoSyncJob] = useState<string | null>(null);
    const autoSync = !!jrJobId && autoSyncJob === jrJobId;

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

    // Check cluster/executor metadata when there is no Slurm job ID so we know whether this is
    // an ssh step (executor === 'ssh') or a non-Slurm/imported job folder.
    const missingSlurmId = !slurmJobId || slurmJobId === NO_JOB_ID;
    const { data: resolvedJob } = useQuery({
        queryKey: ['slurm-job-id', jrJobId],
        queryFn: () => getSlurmJobCluster(jrJobId!),
        enabled: !!jrJobId && missingSlurmId,
        refetchInterval: (query) => {
            const d = query.state.data;
            // ssh steps have no Slurm id
            return d && (d.slurm_id || (d.executor && d.executor !== 'slurm')) ? false : 5000;
        },
    });
    const isSshStep = resolvedJob?.executor === 'ssh';

    // Primary job status query - this is our main data source
    const {
        data: jobStatusData,
        isLoading: statusLoading,
        error: statusError,
        refetch: refetchStatus
    } = useQuery({
        queryKey: ['slurm-job-status-simple', jrJobId, slurmJobId, isSshStep],
        queryFn: () => {
            if (!jrJobId) {
                throw new Error('Missing job IDs');
            }
            // no slurm job id: only call ssh status when bujang says this job is an ssh step
            if (missingSlurmId) {
                return getSshJobStatus(jrJobId);
            }
            return getSlurmJobStatusSimple(jrJobId, slurmJobId!);
        },
        enabled: !!jrJobId && shouldPoll && (!missingSlurmId || isSshStep),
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

    // Opened without its Slurm id (/joblogs/-/<id>: a submission whose output did not show it, a link
    // that only knew the bujang id): ask the server until it knows it (the squeue sync finds it), then
    // no Slurm job, once the server said so (not while it may still find one)
    const canDelete = missingSlurmId && !!resolvedJob && !resolvedJob.slurm_id;
    useEffect(() => {
        if (missingSlurmId && jrJobId && resolvedJob?.slurm_id) {
            const query = searchParams.toString();
            navigate(`${paths.jobLogs(resolvedJob.slurm_id, jrJobId)}${query ? `?${query}` : ''}`, { replace: true });
        }
    }, [missingSlurmId, jrJobId, resolvedJob, navigate, paths, searchParams]);

    // Backup job info query for additional details (non-polling).
    // For local/imported jobs without a Slurm ID (and not ssh steps), load directly from meta/info.json.
    const {
        data: jobInfoData,
        isLoading: jobInfoLoading,
    } = useQuery({
        queryKey: ['slurm-job-info', jrJobId, slurmJobId],
        queryFn: () => {
            const useJobId = slurmJobId && slurmJobId !== '-' ? slurmJobId : undefined;
            return getSlurmJobInfo(jrJobId!, useJobId);
        },
        enabled: !!jrJobId && (!!jobStatus || (missingSlurmId && !isSshStep)),
        staleTime: 60 * 1000, // Cache for 60 seconds
    });

    // Populate status & terminal flag from meta/info.json when no live Slurm/SSH status query runs
    useEffect(() => {
        if (!jobStatus && jobInfoData?.job_state && jobInfoData.job_state.length > 0) {
            const st = String(jobInfoData.job_state[0]);
            if (st) {
                setJobStatus(st);
                const terminal = isStateTerminal(st);
                setIsJobTerminal(terminal);
                if (terminal) setShouldPoll(false);
            }
        }
    }, [jobStatus, jobInfoData]);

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

        // If job has explicit elapsed time, use it (number of seconds or formatted string)
        if (jobData.elapsed !== undefined && jobData.elapsed !== null && jobData.elapsed !== '') {
            if (typeof jobData.elapsed === 'number') {
                return formatElapsedSeconds(jobData.elapsed);
            }
            const asNum = Number(jobData.elapsed);
            if (!Number.isNaN(asNum) && /^\d+(\.\d+)?$/.test(String(jobData.elapsed).trim())) {
                return formatElapsedSeconds(asNum);
            }
            return String(jobData.elapsed);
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

    // Refresh: the server rsyncs the job folder from the login node and asks the cluster for its
    // state now (past the throttle), then the page reads both again
    const [isRefreshing, setIsRefreshing] = useState(false);
    const handleRefresh = async () => {
        if (!jrJobId) return;
        setIsRefreshing(true);
        try {
            const result = await refreshJob(jrJobId);
            if (result.status) {
                queryClient.setQueryData(['slurm-job-status-simple', jrJobId, slurmJobId],
                    { status: result.status, reason: result.reason, held: result.held });
            }
            // a job that was not over may be running again (a requeue): poll its state again
            if (result.status && !isStateTerminal(result.status)) setShouldPoll(true);
            queryClient.invalidateQueries({ queryKey: ['slurm-job-logs'] });
            queryClient.invalidateQueries({ queryKey: ['bujang-job-data', jrJobId] });
            queryClient.invalidateQueries({ queryKey: ['slurm-cluster-status'] });
            queryClient.invalidateQueries({ queryKey: ['slurm-job-id', jrJobId] });
            setCountdown(30);
            toaster.create(result.synced ? {
                title: 'Refreshed',
                description: `Job folder rsynced, state from the cluster: ${result.status ?? 'unknown'}.`,
                type: 'success',
                duration: 3000,
            } : {
                title: 'Not rsynced',
                description: `${result.error ?? 'rsync failed'}. State: ${result.status ?? 'unknown'}.`,
                type: 'warning',
                duration: 10000,
                closable: true,
            });
        } catch (error) {
            toaster.create({
                title: 'Refresh Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsRefreshing(false);
        }
    };

    // the job info bar's slot for the layout bar of the Overview
    const [layoutBarSlot, setLayoutBarSlot] = useState<HTMLDivElement | null>(null);

    // Delete: only a job without a Slurm job (sbatch gave no id, an ssh step); the server checks again
    const [confirmDelete, setConfirmDelete] = useState(false);
    const [isDeleting, setIsDeleting] = useState(false);
    const handleDelete = async () => {
        if (!jrJobId) return;
        setIsDeleting(true);
        try {
            const result = await deleteJobFolder(jrJobId);
            toaster.create({
                title: 'Job Folder Deleted',
                description: `${result.deleted}: removed locally and on the cluster.`,
                type: 'success',
                duration: 5000,
            });
            setConfirmDelete(false);
            queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
            queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
            navigate(-1);
        } catch (error) {
            toaster.create({
                title: 'Delete Refused',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 10000,
                closable: true,
            });
        } finally {
            setIsDeleting(false);
        }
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

                // the logs of the new job (the toast stays up)
                if (result.jr_job_id) navigate(paths.jobLogs(result.job_id || NO_JOB_ID, result.jr_job_id));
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

    // Release state: a held job (pipeline step submitted with --hold)
    const [isReleasing, setIsReleasing] = useState(false);
    const isHeld = !!jobStatusData?.held && jobStatus?.toUpperCase() === 'PENDING';

    const handleRelease = async () => {
        if (!slurmJobId || slurmJobId === '-') return;
        setIsReleasing(true);
        try {
            const result = await releaseSlurmJob(slurmJobId);
            toaster.create({
                title: result.success ? 'Job Released' : 'Release Failed',
                description: result.success ? (result.message || `Job ${slurmJobId} released`) : (result.error || 'Failed to release job'),
                type: result.success ? 'success' : 'error',
                duration: 5000,
            });
            if (result.success) refetchStatus();
        } catch (error) {
            toaster.create({
                title: 'Release Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsReleasing(false);
        }
    };

    // Priority of a pending job (scontrol update Priority=): pending jobs start highest first
    const isPending = jobStatus?.toUpperCase() === 'PENDING';
    const [priorityDraft, setPriorityDraft] = useState<string | null>(null);
    const [isSettingPriority, setIsSettingPriority] = useState(false);

    const handleSetPriority = async () => {
        if (!slurmJobId || slurmJobId === '-' || priorityDraft === null) return;
        const priority = Number(priorityDraft);
        if (!Number.isInteger(priority) || priority < 0) {
            toaster.create({ title: 'Invalid priority', description: 'A whole number, 0 or more', type: 'error', duration: 4000 });
            return;
        }
        setIsSettingPriority(true);
        try {
            const result = await setSlurmJobPriority(slurmJobId, { priority });
            toaster.create({
                title: result.success ? 'Priority Changed' : 'Priority Change Failed',
                description: result.success ? (result.message || `Job ${slurmJobId}: Priority=${priority}`) : (result.error || 'Failed to change the priority'),
                type: result.success ? 'success' : 'error',
                duration: 5000,
            });
            if (result.success) {
                setPriorityDraft(null);
                refetchStatus();
            }
        } catch (error) {
            toaster.create({
                title: 'Priority Change Failed',
                description: (error as ApiError).message || 'An unexpected error occurred',
                type: 'error',
                duration: 5000,
            });
        } finally {
            setIsSettingPriority(false);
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

                // Refresh the logs and the overview after sync
                queryClient.invalidateQueries({ queryKey: ['slurm-job-logs'] });
                queryClient.invalidateQueries({ queryKey: ['bujang-job-data', jrJobId] });
            } else {
                toaster.create({
                    title: 'Early Sync Failed',
                    description: result.error
                        || 'Could not sync job results early. Job may not be running or compute node unavailable.',
                    type: 'warning',
                    // long enough to read the rsync error
                    duration: 15000,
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

    // Automatic early sync, while the job runs: again after twice the time the last one took. A failed
    // one is tried again (the error is shown on the button)
    const { data: autoSyncResult, error: autoSyncFailure } = useQuery({
        queryKey: ['bujang-auto-early-sync', jrJobId, slurmJobId],
        queryFn: async () => {
            const start = performance.now();
            const result = await earlySyncJob(jrJobId!, slurmJobId!);
            const took = (performance.now() - start) / 1000;
            if (result.status === 'ok') {
                queryClient.invalidateQueries({ queryKey: ['slurm-job-logs'] });
                queryClient.invalidateQueries({ queryKey: ['bujang-job-data', jrJobId] });
            }
            return { ...result, took };
        },
        enabled: autoSync && !!slurmJobId && slurmJobId !== '-' && jobStatus?.toUpperCase() === 'RUNNING',
        refetchInterval: ({ state }) => 1000 * (
            state.data?.status === 'ok' && !state.error ? 2 * state.data.took : AUTO_SYNC_RETRY
        ),
        refetchOnWindowFocus: false,
        retry: false,
        gcTime: 0,
    });
    const autoSyncError = autoSyncFailure
        ? ((autoSyncFailure as unknown as ApiError).message || 'An unexpected error occurred')
        : autoSyncResult && autoSyncResult.status !== 'ok'
            ? (autoSyncResult.error || 'Could not sync the job results early')
            : null;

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

    const { data: clusters } = useQuery({
        queryKey: ['slurm-clusters'],
        queryFn: getSlurmClusters,
        enabled: isEditModalOpen,
        refetchOnWindowFocus: false,
        staleTime: 600000,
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
            const { cluster } = jobClusterData ?? await getSlurmJobCluster(jrJobId);
            setEditInitialData({
                cluster,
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
                {/* narrow windows: the buttons wrap under the title instead of being cut */}
                <HStack justify="space-between" flexWrap="wrap" rowGap={2}>
                    <HStack gap={3} flexShrink={0}>
                        <Heading size="lg" mb={2} whiteSpace="nowrap">Job Logs</Heading>
                        {/* 40px high like the outline buttons of the header: 32px items, 3px padding, 1px border */}
                        <SegmentGroup.Root
                            size="sm"
                            mb={2}
                            ml={3}
                            p="3px"
                            gap={1}
                            value={activeTab}
                            onValueChange={(details) => details.value && setActiveTab(details.value)}
                            bg="var(--color-bg-page)"
                            border="1px solid"
                            borderColor="var(--color-border)"
                        >
                            <SegmentGroup.Indicator bg="var(--color-primary)" boxShadow="none" />
                            <SegmentGroup.Items
                                items={[
                                    { value: 'overview', label: 'Overview' },
                                    { value: 'logs', label: 'Logs' },
                                    ...jobTabs.map((t) => ({ value: t.id, label: t.label })),
                                ]}
                                px={3}
                                justifyContent="center"
                                color="var(--color-text-muted)"
                                _hover={{ color: 'var(--color-text)' }}
                                _checked={{ color: 'var(--color-primary-text)', fontWeight: 'semibold' }}
                            />
                        </SegmentGroup.Root>
                        {/* [Refresh | Early Sync | Auto]: what brings the job's state and files here */}
                        <HStack gap={0} mb={2}>
                            <Button
                                variant="outline"
                                onClick={handleRefresh}
                                loading={statusLoading || isRefreshing}
                                borderRightRadius={0}
                                title="rsync the job folder from the login node and ask the cluster for its state now"
                            >
                                <LuRefreshCw />
                                Refresh
                            </Button>
                            <Button
                                variant="outline"
                                colorScheme="orange"
                                onClick={handleEarlySync}
                                loading={isEarlySync}
                                disabled={!slurmJobId || slurmJobId === '-' || isJobTerminal}
                                borderRadius={0}
                                borderLeft="none"
                            >
                                <LuClock />
                                Early Sync
                            </Button>
                            <Button
                                variant={autoSync && !isJobTerminal ? 'solid' : 'outline'}
                                {...(autoSync && !isJobTerminal && !autoSyncError ? {
                                    bg: 'var(--color-primary)',
                                    color: 'var(--color-primary-text)',
                                    _hover: { bg: 'var(--color-primary-hover)' },
                                } : {})}
                                colorPalette={autoSync && autoSyncError ? 'red' : undefined}
                                onClick={() => setAutoSyncJob(autoSync ? null : jrJobId ?? null)}
                                disabled={!slurmJobId || slurmJobId === '-' || isJobTerminal}
                                aria-pressed={autoSync}
                                borderLeftRadius={0}
                                borderLeft="none"
                                px={2}
                                title={autoSync && autoSyncError
                                    ? `Automatic early sync failed, trying again: ${autoSyncError}`
                                    : autoSync
                                        ? `Automatic early sync is on${autoSyncResult ? ` (every ${(2 * autoSyncResult.took).toFixed(1)} s, 2× the last sync)` : ''}: click to stop`
                                        : 'Early sync again and again while the job runs, every 2× the time a sync takes'}
                            >
                                <LuTimer />
                                Auto
                            </Button>
                        </HStack>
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
                    <HStack gap={3} flexWrap="wrap" rowGap={2}>
                        <HStack gap={0}>
                            <Button
                                variant="outline"
                                colorScheme="green"
                                onClick={handleRerun}
                                loading={isRerunning}
                                borderRightRadius={0}
                            >
                                <LuRepeat />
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
                        {isHeld && (
                            <Button
                                variant="outline"
                                colorScheme="orange"
                                onClick={handleRelease}
                                loading={isReleasing}
                                title={`Held (${jobStatusData?.reason}): scontrol release lets slurm schedule it`}
                            >
                                <LuPlay />
                                Release Job
                            </Button>
                        )}
                        {isPending && priorityDraft === null && (
                            <Button
                                variant="outline"
                                onClick={() => setPriorityDraft(String(jobStatusData?.priority ?? ''))}
                                title="scontrol update Priority=: pending jobs start highest priority first (on a real cluster, raising it needs a Slurm operator)"
                            >
                                <LuArrowUpDown />
                                Priority{jobStatusData?.priority !== undefined ? ` ${jobStatusData.priority}` : ''}
                            </Button>
                        )}
                        {isPending && priorityDraft !== null && (
                            <HStack gap={1}>
                                <Input
                                    size="sm"
                                    width="7em"
                                    type="number"
                                    min={0}
                                    autoFocus
                                    value={priorityDraft}
                                    onChange={(e) => setPriorityDraft(e.target.value)}
                                    onKeyDown={(e) => {
                                        if (e.key === 'Enter') handleSetPriority();
                                        if (e.key === 'Escape') setPriorityDraft(null);
                                    }}
                                    aria-label="Priority"
                                />
                                <Button size="sm" onClick={handleSetPriority} loading={isSettingPriority}>Set</Button>
                                <Button size="sm" variant="ghost" onClick={() => setPriorityDraft(null)}>Cancel</Button>
                            </HStack>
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
                        {canDelete && (
                            <Button
                                variant="outline"
                                colorPalette="red"
                                onClick={() => setConfirmDelete(true)}
                                title="This job has no Slurm job: delete its folder here and on the cluster"
                            >
                                <LuTrash2 />
                                Delete
                            </Button>
                        )}
                        {/* Important is the built-in group: one button for both */}
                        {jrJobId && <JobGroupsButton jrJobId={jrJobId} />}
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
                    <Card.Body p={0}>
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
                                        <strong>Slurm Job ID:</strong>{' '}
                                        {missingSlurmId
                                            ? (resolvedJob?.slurm_id || jobInfoData?.job_id || (jobClusterData?.cluster ? `local (${jobClusterData.cluster})` : 'local'))
                                            : slurmJobId}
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
                                    <Badge colorPalette={statusPalette(jobStatus)}>
                                        {jobStatus}
                                    </Badge>
                                    {jobStatusData?.reason && jobStatus.toUpperCase() === 'PENDING' && (
                                        <Badge ml={1} colorPalette={isHeld ? 'orange' : 'gray'} title="squeue pending reason">
                                            {isHeld ? `HELD (${jobStatusData.reason})` : jobStatusData.reason}
                                        </Badge>
                                    )}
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
                            {/* Overview: its layout bar comes here, on the right of the job info (a portal from
                                JobDataOverview); hidden while empty */}
                            {activeTab === 'overview' && (
                                <Box
                                    ref={setLayoutBarSlot}
                                    ml="auto"
                                    css={{ '&:empty': { display: 'none' } }}
                                />
                            )}
                        </Wrap>
                    </Card.Body>
                </Card.Root>

                {jrJobId && <BujangSlot slot="job.top" jobId={jrJobId} slurmJobId={slurmJobId} />}

                {extensionTab && jrJobId && (
                    <Box flex="1" minH={0} overflowY="auto">
                        <ExtensionBoundary name={`tab ${extensionTab.id}`}>
                            <extensionTab.render jobId={jrJobId} slurmJobId={slurmJobId} status={jobStatus} />
                        </ExtensionBoundary>
                    </Box>
                )}

                {/* Logs Display - the logs are local files, show them even when the status could not be fetched */}
                {activeTab === 'overview' && jrJobId && (
                    <Box flex="1" minH={0} overflowY="auto">
                        <JobDataOverview jrJobId={jrJobId} live={!!jobStatus && !isJobTerminal} layoutBarTarget={layoutBarSlot} />
                    </Box>
                )}

                {activeTab === 'logs' && (jobStatus || !statusLoading) && (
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
                {activeTab === 'logs' && !jobStatus && statusLoading && (
                    <Card.Root bg="var(--color-bg-card)" border="1px solid" borderColor="var(--color-border)" flex="1">
                        <Card.Body p={2}>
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

            {/* Delete: confirm */}
            <Dialog.Root
                open={confirmDelete}
                onOpenChange={(details) => { if (!details.open && !isDeleting) setConfirmDelete(false); }}
                role="alertdialog"
            >
                <Dialog.Backdrop />
                <Dialog.Positioner>
                    <Dialog.Content className="bujang-dialog">
                        <Dialog.Header>
                            <Dialog.Title>Delete job folder {jrJobId}?</Dialog.Title>
                        </Dialog.Header>
                        <Dialog.Body>
                            <VStack align="stretch" gap={2}>
                                <Text>This job has no Slurm job. Its folder is deleted from the local cache and from the cluster: its script, logs, outputs and data are gone for good.</Text>
                                <Text color="var(--color-text-muted)" fontSize="sm">
                                    The server refuses if the job turns out to have a Slurm id, is in squeue, is a pipeline run or an ssh step not over yet, or if the cluster cannot be reached.
                                </Text>
                            </VStack>
                        </Dialog.Body>
                        <Dialog.Footer>
                            <Button variant="ghost" onClick={() => setConfirmDelete(false)} disabled={isDeleting}>Cancel</Button>
                            <Button colorPalette="red" onClick={handleDelete} loading={isDeleting}>
                                <LuTrash2 />
                                Delete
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
                    <Dialog.Content className="bujang-dialog" maxW="95vw" maxH="95vh" overflow="hidden" display="flex" flexDirection="column">
                        {/* the form has the title ("Edit & Resubmit Job"): no header of the dialog */}
                        <Dialog.Body flex="1" overflow="auto" p={0}>
                            <JobSubmissionForm
                                templates={templateNames}
                                profiles={profiles || []}
                                clusters={clusters || []}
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