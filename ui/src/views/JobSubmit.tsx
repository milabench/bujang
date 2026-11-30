import React, { useRef, useMemo, Suspense, useState, useEffect } from 'react';
import {
    Grid,
    VStack,
    HStack,
    Field,
    Input,
    NumberInput,
    Text,
    Button,
    Checkbox,
    Box,
    NativeSelect,
    Heading,
    Card,
    Spinner,
    Icon,
} from '@chakra-ui/react';
import { LuCheck, LuX, LuLock, LuCalendar, LuPaperclip } from 'react-icons/lu';
import { toaster } from '../toast';
import { MonacoEditor } from '../components/MonacoEditor';
import type { MonacoCodeEditor } from '../components/MonacoEditor';
import AutocompleteInput from '../components/AutocompleteInput';
import { useSshConnectGate } from '../components/SshConnectDialog';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import {
    submitSlurmJob,
    getSlurmTemplateContent,
    saveSlurmProfile,
    saveSlurmTemplate,
    testSlurmSecret,
    createScheduledJob,
    fileToAttachment,
} from '../api';
import type { SlurmProfile, SlurmJob, ApiError, ScheduledJob } from '../types';

const formatSize = (n: number) =>
    n < 1024 ? `${n} B` : n < 1024 ** 2 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 ** 2).toFixed(1)} MB`;

/** Name of an attached file in input/: its path inside a picked folder, else its name */
const attachmentName = (file: File) => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;

/**
 * Files sent with the job: copied to <job folder>/input/ on the cluster before the job starts,
 * the script finds them in $JR_INPUT_DIR.
 */
const AttachmentsCard: React.FC<{ files: File[]; onChange: (files: File[]) => void }> = ({ files, onChange }) => {
    const fileInput = useRef<HTMLInputElement>(null);
    const folderInput = useRef<HTMLInputElement>(null);
    const add = (list: FileList | null) => {
        if (!list) return;
        const byName = new Map(files.map(f => [attachmentName(f), f]));
        Array.from(list).forEach(f => byName.set(attachmentName(f), f));
        onChange(Array.from(byName.values()));
    };
    const total = files.reduce((n, f) => n + f.size, 0);
    return (
        <Card.Root bg="var(--color-bg-card)" borderWidth="1px" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm" p={4}>
            <VStack align="stretch" gap={3}>
                <HStack justify="space-between" wrap="wrap" gap={2}>
                    <Heading size="sm" fontWeight="semibold" color="var(--color-text)">
                        <HStack gap={2}><LuPaperclip /> Attached files</HStack>
                    </Heading>
                    <HStack gap={2}>
                        <Button size="xs" variant="outline" onClick={() => fileInput.current?.click()}>Add files</Button>
                        <Button size="xs" variant="outline" onClick={() => folderInput.current?.click()}>Add a folder</Button>
                    </HStack>
                </HStack>
                <input ref={fileInput} type="file" multiple hidden onChange={(e) => { add(e.target.files); e.target.value = ''; }} />
                <input
                    ref={folderInput}
                    type="file"
                    multiple
                    hidden
                    {...({ webkitdirectory: '', directory: '' } as Record<string, string>)}
                    onChange={(e) => { add(e.target.files); e.target.value = ''; }}
                />
                <Text fontSize="xs" color="var(--color-text-muted)">
                    Copied to <code>input/</code> of the job folder on the cluster before the job starts: the script reads
                    them from <code>$JR_INPUT_DIR</code> and writes its results to <code>$JR_OUTPUT_DIR</code>.
                </Text>
                {files.length > 0 && (
                    <VStack align="stretch" gap={1}>
                        {files.map(f => (
                            <HStack key={attachmentName(f)} justify="space-between" fontSize="sm">
                                <Text fontFamily="mono" fontSize="xs" color="var(--color-text)" truncate>input/{attachmentName(f)}</Text>
                                <HStack gap={2} flexShrink={0}>
                                    <Text fontSize="xs" color="var(--color-text-muted)">{formatSize(f.size)}</Text>
                                    <Button size="2xs" variant="ghost" aria-label={`Remove ${attachmentName(f)}`}
                                            onClick={() => onChange(files.filter(x => x !== f))}>
                                        <LuX />
                                    </Button>
                                </HStack>
                            </HStack>
                        ))}
                        <Text fontSize="xs" color="var(--color-text-muted)">{files.length} files, {formatSize(total)} in all</Text>
                    </VStack>
                )}
            </VStack>
        </Card.Root>
    );
};

const CRON_PRESETS: { label: string; cron: string }[] = [
    { label: 'Daily at midnight',       cron: '0 0 * * *' },
    { label: 'Weekly on Sunday at 2am', cron: '0 2 * * 0' },
    { label: 'Monthly on the 1st',      cron: '0 0 1 * *' },
    { label: 'Weekdays at midnight',    cron: '0 0 * * 1-5' },
    { label: 'Custom',                  cron: '' },
];

// Utility function to parse export variables from script content
// if only_constant=true then ignores exported variables that are derived
const parseExportVariables = (script: string, only_constant: boolean = true): Record<string, string> => {

    const exportRegex = only_constant ?
        /export\s+([A-Z_][A-Z0-9_]*)\s*=\s*([^$\n\r]*)\n/gi :
        /export\s+([A-Z_][A-Z0-9_]*)\s*=\s*([^\n\r]*)\n/gi;

    const variables: Record<string, string> = {};
    let match;

    while ((match = exportRegex.exec(script)) !== null) {
        const [, varName, varValue] = match;
        // Clean up the value by removing outer quotes but preserve intentional spaces
        let cleanValue = varValue;

        // Check if the value is wrapped in quotes and remove them, preserving content inside
        if ((cleanValue.startsWith('"') && cleanValue.endsWith('"')) ||
            (cleanValue.startsWith("'") && cleanValue.endsWith("'"))) {
            cleanValue = cleanValue.slice(1, -1);
        } else {
            // Only trim if not quoted to avoid removing intentional spaces
            cleanValue = cleanValue.trim();
        }

        variables[varName] = cleanValue;
    }

    return variables;
};

// Pattern to detect secret references in variable values
const SECRET_PATTERN = /\{\{\s*secrets\.(\w+)\s*\}\}/;

const extractSecretName = (value: string): string | null => {
    const match = SECRET_PATTERN.exec(value);
    return match ? match[1] : null;
};

// Utility function to update script with new export variable values
const updateScriptWithExportVars = (script: string, scriptArgs: Record<string, string>): string => {
    let updatedScript = script;

    Object.entries(scriptArgs).forEach(([varName, varValue]) => {
        const exportRegex = new RegExp(`(export\\s+${varName}\\s*=\\s*)([^\\n\\r]*)`, 'gi');

        // Quote the value if it contains spaces or special characters, or if it's empty
        let quotedValue = varValue;
        if (varValue === '' || /\s/.test(varValue) || /[|&;<>(){}[\]$`"']/.test(varValue)) {
            quotedValue = `"${varValue.replace(/"/g, '\\"')}"`;
        }

        const replacement = `$1${quotedValue}`;
        updatedScript = updatedScript.replace(exportRegex, replacement);
    });

    return updatedScript;
};

export interface JobSubmissionInitialData {
    script?: string;
    job_name?: string;
    sbatch_args?: string[];
}

interface ClusterOption {
    name: string;
    ssh: string;
}

/** The last cluster / profile / template picked on the submit page, restored on the next visit */
const SUBMIT_SELECTION_KEY = 'bujang-submit-selection';

interface SavedSelection {
    cluster?: string;
    profile?: string;
    template?: string;
}

function loadSavedSelection(): SavedSelection {
    try {
        const raw = localStorage.getItem(SUBMIT_SELECTION_KEY);
        const parsed = raw ? JSON.parse(raw) : null;
        return parsed && typeof parsed === 'object' ? parsed : {};
    } catch {
        return {};
    }
}

function saveSelection(selection: SavedSelection): void {
    try {
        localStorage.setItem(SUBMIT_SELECTION_KEY, JSON.stringify(selection));
    } catch {
        // storage unavailable (private window, blocked site data): the URL still keeps the selection
    }
}

interface JobSubmissionFormProps {
    templates?: string[];
    profiles: SlurmProfile[];
    clusters?: ClusterOption[];
    activeJobs?: SlurmJob[];
    onClose?: () => void;
    initialData?: JobSubmissionInitialData;
    // keep the cluster / profile / template in the URL (?cluster=&profile=&template=): a refresh
    // keeps the selection and reloads them, so an edited profile or script is picked up
    syncUrl?: boolean;
}

export const JobSubmissionForm: React.FC<JobSubmissionFormProps> = ({
    templates = [],
    profiles = [],
    clusters = [],
    activeJobs = [],
    onClose,
    initialData,
    syncUrl = false
}) => {
    const queryClient = useQueryClient();

    const [searchParams, setSearchParams] = useSearchParams();
    // read once: the URL is then written from the selection.
    // URL first, then the last selection saved in localStorage, then the defaults.
    const [urlSelection] = useState(() => {
        if (!syncUrl) return { cluster: null, profile: null, template: null };
        const saved = loadSavedSelection();
        const fromUrl = searchParams.has('cluster') || searchParams.has('profile') || searchParams.has('template');
        const pick = (key: keyof SavedSelection) => (fromUrl ? searchParams.get(key) : saved[key] ?? null);
        return { cluster: pick('cluster'), profile: pick('profile'), template: pick('template') };
    });

    // No form state needed - we'll build the data on-demand from refs

    const [selectedProfile, setSelectedProfile] = useState<string>('');
    const [selectedTemplate, setSelectedTemplate] = useState<string>('');
    const [selectedCluster, setSelectedCluster] = useState<string>(urlSelection.cluster || 'mila');

    // Controlled state for NumberInput components
    const [nodes, setNodes] = useState<string>('');
    const [ntasks, setNtasks] = useState<string>('');
    const [cpusPerTask, setCpusPerTask] = useState<string>('');
    const [ntasksPerNode, setNtasksPerNode] = useState<string>('');
    const [exclusive, setExclusive] = useState<boolean>(false);
    // sbatch arguments without a form field (--gpus, --tmp, ...), space separated
    const [extraArgs, setExtraArgs] = useState<string>('');

    // Files sent with the job (input/ of the job folder)
    const [attachments, setAttachments] = useState<File[]>([]);

    // Schedule state
    const [scheduleName, setScheduleName] = useState<string>('');
    const [cronPreset, setCronPreset] = useState<string>(CRON_PRESETS[0].cron);
    const [cronCustom, setCronCustom] = useState<string>(CRON_PRESETS[0].cron);
    const isCustomCron = cronPreset === '';
    const effectiveCron = isCustomCron ? cronCustom : cronPreset;

    // Mutations
    const sshGate = useSshConnectGate();
    const submitJobMutation = useMutation({
        mutationFn: submitSlurmJob,
        onSuccess: (data) => {
            toaster.create({
                title: 'Job Submitted',
                description: `Job ${data.job_id} submitted successfully`,
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['slurm-jobs'] });
            queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
            setAttachments([]);
            if (onClose) onClose();
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Submission Failed',
                description: error.message || 'Failed to submit job',
                type: 'error',
                duration: 5000,
            });
        },
    });

    const pendingEditorContent = useRef<string | null>(null);

    const loadTemplateMutation = useMutation({
        mutationFn: getSlurmTemplateContent,
        onSuccess: (content) => {
            if (editorRef.current) {
                editorRef.current.setValue(content);
            } else {
                pendingEditorContent.current = content;
            }
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Template Loading Failed',
                description: error.message || 'Failed to load template content',
                type: 'error',
                duration: 5000,
            });
        },
    });

    const saveProfileMutation = useMutation({
        mutationFn: saveSlurmProfile,
        onSuccess: (data) => {
            toaster.create({
                title: 'Profile Saved',
                description: data.message || 'Profile saved successfully',
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['slurm-profiles'] });
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Profile Save Failed',
                description: error.message || 'Failed to save profile',
                type: 'error',
                duration: 5000,
            });
        },
    });

    const saveTemplateMutation = useMutation({
        mutationFn: saveSlurmTemplate,
        onSuccess: (data) => {
            toaster.create({
                title: 'Template Saved',
                description: data.message || 'Template saved successfully',
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['slurm-templates'] });
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Template Save Failed',
                description: error.message || 'Failed to save template',
                type: 'error',
                duration: 5000,
            });
        },
    });

    const saveScheduledMutation = useMutation({
        mutationFn: createScheduledJob,
        onSuccess: (data: ScheduledJob) => {
            toaster.create({
                title: 'Scheduled Job Created',
                description: `"${data.name}" saved with schedule: ${data.cron_expression}`,
                type: 'success',
                duration: 5000,
            });
            queryClient.invalidateQueries({ queryKey: ['scheduled-jobs'] });
        },
        onError: (error: ApiError) => {
            toaster.create({
                title: 'Failed to Create Scheduled Job',
                description: error.message || 'Unknown error',
                type: 'error',
                duration: 5000,
            });
        },
    });

    // Refs for uncontrolled inputs - much more performant
    const editorRef = useRef<MonacoCodeEditor | null>(null);
    const jobNameRef = useRef<HTMLInputElement>(null);
    const partitionRef = useRef<HTMLInputElement>(null);

    const memRef = useRef<HTMLInputElement>(null);
    const timeLimitRef = useRef<HTMLInputElement>(null);
    const gpusPerTaskRef = useRef<HTMLInputElement>(null);


    const exportVarsRef = useRef<HTMLInputElement>(null);
    const nodelistRef = useRef<HTMLInputElement>(null);
    const dependencyEventRef = useRef<HTMLSelectElement>(null);
    const dependencyJobRef = useRef<HTMLSelectElement>(null);

    // Profiles are the node chunks of a cluster, only offer the ones of the selected cluster
    const clusterProfiles = profiles.filter(p => (p.cluster || 'mila') === selectedCluster);

    const handleClusterSelect = (clusterName: string) => {
        setSelectedCluster(clusterName);
        if (!profiles.some(p => p.name === selectedProfile && (p.cluster || 'mila') === clusterName)) {
            setSelectedProfile('');
        }
    };

    // Handler functions
    const handleProfileSelect = (profileName: string) => {
        setSelectedProfile(profileName);
        const selectedProfileData = clusterProfiles.find(p => p.name === profileName);
        if (selectedProfileData) {
            if (selectedProfileData.cluster) {
                setSelectedCluster(selectedProfileData.cluster);
            }
            if (jobNameRef.current) {
                jobNameRef.current.value = selectedProfileData.parsed_args.job_name || '';
            }
            if (partitionRef.current) {
                partitionRef.current.value = selectedProfileData.parsed_args.partition || '';
            }
            setNodes(selectedProfileData.parsed_args.nodes?.toString() || '');
            setNtasks(selectedProfileData.parsed_args.ntasks?.toString() || '');
            setCpusPerTask(selectedProfileData.parsed_args.cpus_per_task?.toString() || '');
            setNtasksPerNode(selectedProfileData.parsed_args.ntasks_per_node?.toString() || '');
            if (memRef.current) {
                memRef.current.value = selectedProfileData.parsed_args.mem || '';
            }
            if (timeLimitRef.current) {
                timeLimitRef.current.value = selectedProfileData.parsed_args.time_limit || '';
            }
            if (gpusPerTaskRef.current) {
                gpusPerTaskRef.current.value = selectedProfileData.parsed_args.gpus_per_task || '';
            }
            setExclusive(selectedProfileData.parsed_args.exclusive || false);
            setExtraArgs((selectedProfileData.parsed_args.extra || []).join(' '));
            if (exportVarsRef.current) {
                exportVarsRef.current.value = selectedProfileData.parsed_args.export || '';
            }
            if (nodelistRef.current) {
                nodelistRef.current.value = selectedProfileData.parsed_args.nodelist || '';
            }
        }
    };

    const handleTemplateSelect = (templateName: string) => {
        setSelectedTemplate(templateName);
        if (templateName && templates?.includes(templateName)) {
            loadTemplateMutation.mutate(templateName);
        }
    };

    // Guards for the one-time mount effect below
    const defaultProfileApplied = useRef(false);
    const defaultTemplateApplied = useRef(false);

    const handleSaveProfile = () => {
        const profileName = selectedProfile.trim();
        if (!profileName) {
            toaster.create({
                title: 'Profile Name Required',
                description: 'Please select or enter a profile name to save the current configuration.',
                type: 'warning',
                duration: 5000,
            });
            return;
        }

        const sbatch_args: string[] = [];
        const jobName = jobNameRef.current?.value;
        const partition = partitionRef.current?.value;
        const nodesValue = nodes;
        const ntasksValue = ntasks;
        const cpusPerTaskValue = cpusPerTask;
        const mem = memRef.current?.value;
        const timeLimit = timeLimitRef.current?.value;
        const gpusPerTask = gpusPerTaskRef.current?.value;
        const ntasksPerNodeValue = ntasksPerNode;
        const exportVars = exportVarsRef.current?.value;
        const nodelist = nodelistRef.current?.value;

        if (jobName) sbatch_args.push(`--job-name=${jobName}`);
        if (partition) sbatch_args.push(`--partition=${partition}`);
        if (nodesValue) sbatch_args.push(`--nodes=${nodesValue}`);
        if (ntasksValue) sbatch_args.push(`--ntasks=${ntasksValue}`);
        if (cpusPerTaskValue) sbatch_args.push(`--cpus-per-task=${cpusPerTaskValue}`);
        if (mem) sbatch_args.push(`--mem=${mem}`);
        if (timeLimit) sbatch_args.push(`--time=${timeLimit}`);
        if (gpusPerTask) sbatch_args.push(`--gpus-per-task=${gpusPerTask}`);
        if (ntasksPerNodeValue) sbatch_args.push(`--ntasks-per-node=${ntasksPerNodeValue}`);
        if (exclusive) sbatch_args.push('--exclusive');
        if (exportVars) sbatch_args.push(`--export=${exportVars}`);
        if (nodelist) sbatch_args.push(`-w ${nodelist}`);
        sbatch_args.push(...extraArgs.split(/\s+/).filter(a => a !== ''));

        const filteredArgs = sbatch_args.filter(arg => !arg.startsWith('--dependency'));

        saveProfileMutation.mutate({
            name: profileName,
            description: '',
            cluster: selectedCluster,
            sbatch_args: filteredArgs
        });
    };

    const handleSaveTemplate = () => {
        const templateName = selectedTemplate.trim();
        if (!templateName) {
            toaster.create({
                title: 'Template Name Required',
                description: 'Please select or enter a template name to save the current script.',
                type: 'warning',
                duration: 5000,
            });
            return;
        }

        const scriptContent = editorRef.current?.getValue() || '';
        if (!scriptContent.trim()) {
            toaster.create({
                title: 'Script Content Required',
                description: 'Please enter script content before saving as template.',
                type: 'warning',
                duration: 5000,
            });
            return;
        }

        saveTemplateMutation.mutate({
            name: templateName,
            content: scriptContent
        });
    };

    const _collectSbatchArgs = (): string[] => {
        const args: string[] = [];
        const partition = partitionRef.current?.value;
        const nodesValue = nodes;
        const ntasksValue = ntasks;
        const cpusPerTaskValue = cpusPerTask;
        const mem = memRef.current?.value;
        const timeLimit = timeLimitRef.current?.value;
        const gpusPerTask = gpusPerTaskRef.current?.value;
        const ntasksPerNodeValue = ntasksPerNode;
        const exportVars = exportVarsRef.current?.value;
        const nodelist = nodelistRef.current?.value;
        const dependencyEvent = dependencyEventRef.current?.value;
        const dependencyJobId = dependencyJobRef.current?.value;

        if (partition && partition.trim() !== '') args.push(`--partition=${partition}`);
        if (nodesValue && nodesValue.trim() !== '') args.push(`--nodes=${nodesValue}`);
        if (ntasksValue && ntasksValue.trim() !== '') args.push(`--ntasks=${ntasksValue}`);
        if (cpusPerTaskValue && cpusPerTaskValue.trim() !== '') args.push(`--cpus-per-task=${cpusPerTaskValue}`);
        if (mem && mem.trim() !== '') args.push(`--mem=${mem}`);
        if (timeLimit && timeLimit.trim() !== '') args.push(`--time=${timeLimit}`);
        if (gpusPerTask && gpusPerTask.trim() !== '') args.push(`--gpus-per-task=${gpusPerTask}`);
        if (ntasksPerNodeValue && ntasksPerNodeValue.trim() !== '') args.push(`--ntasks-per-node=${ntasksPerNodeValue}`);
        if (exclusive) args.push('--exclusive');
        if (exportVars && exportVars.trim() !== '') args.push(`--export=${exportVars}`);
        if (nodelist && nodelist.trim() !== '') args.push(`-w ${nodelist}`);
        args.push(...extraArgs.split(/\s+/).filter(a => a !== ''));
        if (dependencyEvent && dependencyJobId) {
            args.push(`--dependency=${dependencyEvent}:${dependencyJobId}`);
        }
        return args;
    };

    const _collectScriptArgs = (): Record<string, string> => {
        const result: Record<string, string> = {};
        const container = document.getElementById('script-args-container');
        if (container) {
            container.querySelectorAll('input[data-arg-name]').forEach((input) => {
                const name = input.getAttribute('data-arg-name');
                const value = (input as HTMLInputElement).value;
                if (name) result[name] = value;
            });
        }
        return result;
    };

    const handleSubmitJob = async () => {
        let files;
        try {
            files = attachments.length
                ? await Promise.all(attachments.map(f => fileToAttachment(f, attachmentName(f))))
                : undefined;
        } catch (error) {
            toaster.create({ title: 'Cannot read the attached files', description: String(error), type: 'error', duration: 5000 });
            return;
        }
        const request = {
            script: editorRef.current?.getValue() || '',
            job_name: jobNameRef.current?.value || 'bujang_job',
            cluster: selectedCluster,
            sbatch_args: _collectSbatchArgs(),
            script_args: _collectScriptArgs(),
            files,
        };
        // a cluster without an open ssh connection (MFA): log in first, then submit
        await sshGate.ensure(selectedCluster, () => submitJobMutation.mutate(request));
    };

    const handleSaveScheduled = () => {
        const name = scheduleName.trim();
        if (!name) {
            toaster.create({ title: 'Schedule name required', type: 'warning', duration: 3000 });
            return;
        }
        if (!effectiveCron.trim()) {
            toaster.create({ title: 'Cron expression required', type: 'warning', duration: 3000 });
            return;
        }
        const script = editorRef.current?.getValue() || '';
        if (!script.trim()) {
            toaster.create({ title: 'Script content required', type: 'warning', duration: 3000 });
            return;
        }
        const templateName = selectedTemplate.trim();
        saveScheduledMutation.mutate({
            name,
            cron_expression: effectiveCron,
            cluster: selectedCluster,
            script,
            sbatch_args: _collectSbatchArgs(),
            job_name_prefix: jobNameRef.current?.value || null,
            // Only track it as a source template if it's actually a saved
            // template on disk -- a free-typed name the user never saved
            // has nothing to detect drift against.
            source_template: templates?.includes(templateName) ? templateName : null,
        });
    };
    // Apply initial data when provided (e.g., from "Edit & Resubmit"), or otherwise
    // apply the form defaults once profiles/templates have loaded. These two are
    // mutually exclusive (initialData vs. no initialData) and are combined into a
    // single effect below because they both initialize the same set of uncontrolled
    // input refs -- keeping them as separate effects trips the compiler's
    // cross-effect mutation check even though only one branch ever actually runs.
    const initialDataApplied = useRef(false);
    useEffect(() => {
        if (initialData) {
            if (initialDataApplied.current) return;
            initialDataApplied.current = true;

            if (initialData.job_name && jobNameRef.current) {
                jobNameRef.current.value = initialData.job_name;
            }

            // Script is applied via the MonacoEditor value prop or onMount callback
            if (initialData.sbatch_args) {
                const parseSbatchArg = (args: string[], prefix: string): string | undefined => {
                    const arg = args.find(a => a.startsWith(prefix));
                    return arg ? arg.split('=', 2)[1] : undefined;
                };

                const partition = parseSbatchArg(initialData.sbatch_args, '--partition=');
                if (partition && partitionRef.current) partitionRef.current.value = partition;

                const nodesVal = parseSbatchArg(initialData.sbatch_args, '--nodes=');
                // eslint-disable-next-line react-hooks/set-state-in-effect -- one-time hydration of form state from an initialData prop (e.g. "Edit & Resubmit"), guarded by initialDataApplied so it only runs once per mount.
                if (nodesVal) setNodes(nodesVal);

                const ntasksVal = parseSbatchArg(initialData.sbatch_args, '--ntasks=');
                if (ntasksVal) setNtasks(ntasksVal);

                const cpusVal = parseSbatchArg(initialData.sbatch_args, '--cpus-per-task=');
                if (cpusVal) setCpusPerTask(cpusVal);

                const ntasksPerNodeVal = parseSbatchArg(initialData.sbatch_args, '--ntasks-per-node=');
                if (ntasksPerNodeVal) setNtasksPerNode(ntasksPerNodeVal);

                const memVal = parseSbatchArg(initialData.sbatch_args, '--mem=');
                if (memVal && memRef.current) memRef.current.value = memVal;

                const timeVal = parseSbatchArg(initialData.sbatch_args, '--time=');
                if (timeVal && timeLimitRef.current) timeLimitRef.current.value = timeVal;

                const gpusVal = parseSbatchArg(initialData.sbatch_args, '--gpus-per-task=');
                if (gpusVal && gpusPerTaskRef.current) gpusPerTaskRef.current.value = gpusVal;

                if (initialData.sbatch_args.includes('--exclusive')) setExclusive(true);

                const exportVal = parseSbatchArg(initialData.sbatch_args, '--export=');
                if (exportVal && exportVarsRef.current) exportVarsRef.current.value = exportVal;

                // Handle -w (nodelist) - can be "-w value" or "-w=value"
                const nodelistIdx = initialData.sbatch_args.findIndex(a => a === '-w' || a.startsWith('-w '));
                if (nodelistIdx >= 0 && nodelistRef.current) {
                    const arg = initialData.sbatch_args[nodelistIdx];
                    const val = arg === '-w'
                        ? initialData.sbatch_args[nodelistIdx + 1]
                        : arg.replace(/^-w\s*/, '');
                    if (val) nodelistRef.current.value = val;
                }
            }
            return;
        }

        // No initialData: apply the profile / template the URL (or the saved selection) picks,
        // once they are loaded. Neither: nothing is preselected.
        const defaultProfile = urlSelection.profile ?? '';
        const defaultTemplate = urlSelection.template ?? '';

        if (!defaultProfileApplied.current && clusterProfiles.some(p => p.name === defaultProfile) && !selectedProfile) {
            handleProfileSelect(defaultProfile);
            defaultProfileApplied.current = true;
        }
        if (!defaultTemplateApplied.current && templates?.includes(defaultTemplate) && !selectedTemplate) {
            handleTemplateSelect(defaultTemplate);
            defaultTemplateApplied.current = true;
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps -- handleProfileSelect/handleTemplateSelect/selectedProfile/selectedTemplate intentionally excluded: this is a run-once (per initialData/profiles/templates arrival) effect guarded by ref flags; the handlers are recreated every render and adding them (or the state they set) as deps would just cause redundant re-invocations, not additional side effects, but wrapping them in useCallback risks changing their identity semantics elsewhere in this large form -- not worth the risk for a mount-time-only effect.
    }, [initialData, profiles, templates]);

    // Selection -> URL (replace: no history entry per click) and localStorage
    useEffect(() => {
        if (!syncUrl) return;
        setSearchParams((prev) => {
            const next = new URLSearchParams(prev);
            const set = (key: string, value: string) => (value ? next.set(key, value) : next.delete(key));
            set('cluster', selectedCluster);
            set('profile', selectedProfile);
            set('template', selectedTemplate);
            return next;
        }, { replace: true });
        // don't save while a restored profile / template waits for its list to load: it is still
        // empty, and saving it would wipe the saved selection if the page is left before that
        const profilePending = !selectedProfile && !!urlSelection.profile && !defaultProfileApplied.current;
        const templatePending = !selectedTemplate && !!urlSelection.template && !defaultTemplateApplied.current;
        if (profilePending || templatePending) return;
        saveSelection({ cluster: selectedCluster, profile: selectedProfile, template: selectedTemplate });
    }, [syncUrl, selectedCluster, selectedProfile, selectedTemplate, setSearchParams]);

    // Minimal state only for displaying script args section (not for values)
    const [scriptArgsDisplay, setScriptArgsDisplay] = React.useState<Record<string, string>>({});

    // Secret resolution status: maps secret name -> 'ok' | 'missing' | 'loading'
    const [secretStatus, setSecretStatus] = useState<Record<string, 'ok' | 'missing' | 'loading'>>({});

    useEffect(() => {
        const secretNames: string[] = [];
        for (const value of Object.values(scriptArgsDisplay)) {
            const name = extractSecretName(value);
            if (name && !secretNames.includes(name)) {
                secretNames.push(name);
            }
        }

        if (secretNames.length === 0) {
            // eslint-disable-next-line react-hooks/set-state-in-effect -- part of the async secret-resolution effect below (testSlurmSecret calls); this branch just short-circuits when there is nothing to check.
            setSecretStatus({});
            return;
        }

        setSecretStatus(prev => {
            const next: Record<string, 'ok' | 'missing' | 'loading'> = {};
            for (const name of secretNames) {
                next[name] = prev[name] === 'ok' || prev[name] === 'missing' ? prev[name] : 'loading';
            }
            return next;
        });

        let cancelled = false;
        const check = async () => {
            for (const name of secretNames) {
                if (cancelled) return;
                const result = await testSlurmSecret(name);
                if (cancelled) return;
                setSecretStatus(prev => ({ ...prev, [name]: result ? 'ok' : 'missing' }));
            }
        };
        check();

        return () => { cancelled = true; };
    }, [scriptArgsDisplay]);

    // No more state for editor content - completely uncontrolled!
    // We'll read script args from DOM and editor content from Monaco editor directly

    // Function to refresh/extract arguments from script
    const refreshScriptArgs = () => {
        // Get current content from the editor (this should have the latest changes)
        const currentScript = editorRef.current?.getValue() || '';

        const newScriptArgs = parseExportVariables(currentScript, true);

        // Is this still necessary
        setScriptArgsDisplay(newScriptArgs);

        // Update the input field values directly
        const scriptArgsContainer = document.getElementById('script-args-container');
        if (scriptArgsContainer) {
            const inputs = scriptArgsContainer.querySelectorAll('input[data-arg-name]');
            inputs.forEach((input) => {
                const argName = input.getAttribute('data-arg-name');
                if (argName && newScriptArgs[argName] !== undefined) {
                    (input as HTMLInputElement).value = newScriptArgs[argName];
                }
            });
        }
    };

    // Function to apply arguments back to script
    const applyScriptArgs = () => {
        // Get current script args from DOM inputs
        const currentScriptArgs: Record<string, string> = {};
        const scriptArgsContainer = document.getElementById('script-args-container');
        if (scriptArgsContainer) {
            const inputs = scriptArgsContainer.querySelectorAll('input[data-arg-name]');
            inputs.forEach((input) => {
                const argName = input.getAttribute('data-arg-name');
                const value = (input as HTMLInputElement).value;
                if (argName) {
                    currentScriptArgs[argName] = value;
                }
            });
        }

        const currentScript = editorRef.current?.getValue() || '';
        const updatedScript = updateScriptWithExportVars(currentScript, currentScriptArgs);

        if (editorRef.current) {
            editorRef.current.setValue(updatedScript);
        }

        // No need to update form state - we don't have any
    };

    // No more handleScriptArgChange - script args are now uncontrolled!

    // Note: We no longer need currentDependency since we're using uncontrolled inputs





    // Filter jobs to only show running and pending jobs for dependencies
    const dependencyJobs = useMemo(() => {
        return activeJobs.filter(job =>
            job.job_state?.[0]?.toLowerCase() === 'running' ||
            job.job_state?.[0]?.toLowerCase() === 'pending'
        );
    }, [activeJobs]);

    return (
        <Box width="100%" height="100%" p={6} bg="var(--color-bg-page)">
            <VStack align="stretch" gap={6} height="100%">
                <HStack justify="space-between" align="center" mb={2} gap={4} flexWrap="wrap">
                    <Heading size="lg" fontWeight="bold" color="var(--color-text)" flexShrink={0}>
                        {initialData ? 'Edit & Resubmit Job' : 'Submit New Job'}
                    </Heading>

                    <HStack gap={2} flex={1} justify="flex-end" minW={0} flexWrap="wrap">
                        <Input
                            value={scheduleName}
                            onChange={(e) => setScheduleName(e.target.value)}
                            placeholder="Schedule name"
                            size="sm"
                            w="150px"
                            flexShrink={1}
                        />
                        <NativeSelect.Root size="sm" w="170px" flexShrink={1}>
                            <NativeSelect.Field
                                value={cronPreset}
                                onChange={(e) => {
                                    setCronPreset(e.target.value);
                                    if (e.target.value !== '') setCronCustom(e.target.value);
                                }}
                            >
                                {CRON_PRESETS.map(p => (
                                    <option key={p.cron || '__custom'} value={p.cron}>{p.label}</option>
                                ))}
                            </NativeSelect.Field>
                        </NativeSelect.Root>
                        <Input
                            value={isCustomCron ? cronCustom : cronPreset}
                            onChange={(e) => { setCronCustom(e.target.value); setCronPreset(''); }}
                            fontFamily="mono"
                            placeholder="* * * * *"
                            size="sm"
                            w="120px"
                            flexShrink={1}
                        />
                        <Button
                            variant="outline"
                            onClick={handleSaveScheduled}
                            loading={saveScheduledMutation.isPending}
                            fontWeight="medium"
                            size="sm"
                            flexShrink={0}
                        >
                            <LuCalendar /> Schedule
                        </Button>
                        <Button
                            onClick={handleSubmitJob}
                            loading={submitJobMutation.isPending}
                            fontWeight="medium"
                            size="sm"
                            bg="var(--color-primary)"
                            color="var(--color-primary-text)"
                            _hover={{ bg: 'var(--color-primary-hover)' }}
                            flexShrink={0}
                        >
                            {initialData ? 'Resubmit Job' : 'Submit Job'}
                        </Button>
                    </HStack>
                </HStack>

                <Grid templateColumns="repeat(2, 1fr)" gap={6} width="100%" flex="1" overflow="hidden">
                    {/* Left Column - Slurm Options */}
                    <VStack align="stretch" gap={4} overflowY="auto" pr={2}>
                        {/* Profile Section */}
                        <Card.Root
                            bg="var(--color-bg-card)"
                            borderWidth="1px"
                            borderColor="var(--color-border)"
                            borderRadius="lg"
                            boxShadow="sm"
                            p={4}
                        >
                            <VStack align="stretch" gap={3}>
                                <Heading size="sm" fontWeight="semibold" color="var(--color-text)">
                                    Slurm Profile
                                </Heading>
                                <HStack gap={4} align="center">
                                    <HStack gap={2} align="center" flex={3} minW={0}>
                                        <Text fontSize="sm" fontWeight="medium" color="var(--color-text)" whiteSpace="nowrap">Cluster:</Text>
                                        <NativeSelect.Root size="md" flex={1}>
                                            <NativeSelect.Field
                                                value={selectedCluster}
                                                onChange={(e) => handleClusterSelect(e.target.value)}
                                            >
                                                {clusters.map((c) => (
                                                    <option key={c.name} value={c.name}>{c.name}</option>
                                                ))}
                                                {clusters.length === 0 && (
                                                    <option value="mila">mila</option>
                                                )}
                                            </NativeSelect.Field>
                                        </NativeSelect.Root>
                                    </HStack>
                                    <HStack gap={2} align="center" flex={6} minW={0}>
                                        <Text fontSize="sm" fontWeight="medium" color="var(--color-text)" whiteSpace="nowrap">Profile:</Text>
                                        <Box flex={1} minW="200px">
                                            <AutocompleteInput
                                                value={selectedProfile}
                                                onChange={setSelectedProfile}
                                                onSelect={handleProfileSelect}
                                                suggestions={clusterProfiles.map(p => p.name)}
                                                placeholder="Select a profile or enter custom name"
                                                size="md"
                                                width="100%"
                                                renderSuggestion={(suggestion) => {
                                                    const profile = clusterProfiles.find(p => p.name === suggestion);
                                                    return (
                                                        <VStack align="start" gap={0}>
                                                            <Text fontWeight="medium" color="var(--color-text)">{suggestion}</Text>
                                                            {profile?.description && (
                                                                <Text fontSize="xs" color="var(--color-text-muted)">
                                                                    {profile.description}
                                                                </Text>
                                                            )}
                                                        </VStack>
                                                    );
                                                }}
                                            />
                                        </Box>
                                        <Button
                                            variant="outline"
                                            onClick={handleSaveProfile}
                                            loading={saveProfileMutation.isPending}
                                            size="md"
                                            fontWeight="medium"
                                            flexShrink={0}
                                        >
                                            Save Profile
                                        </Button>
                                    </HStack>
                                </HStack>
                            </VStack>
                        </Card.Root>

                        {/* Slurm Arguments Section */}
                        <Card.Root
                            bg="var(--color-bg-card)"
                            borderWidth="1px"
                            borderColor="var(--color-border)"
                            borderRadius="lg"
                            boxShadow="sm"
                            p={4}
                        >
                            <VStack align="stretch" gap={4}>
                                <Heading size="sm" fontWeight="semibold" color="var(--color-text)">
                                    Slurm Arguments
                                </Heading>

                                <Field.Root>
                                    <HStack gap={3} align="center">
                                        <Field.Label minW="120px" mb={0} color="var(--color-text)">Job Name</Field.Label>
                                        <Input
                                            ref={jobNameRef}
                                            defaultValue={initialData?.job_name || "bujang_job"}
                                            placeholder="bujang_job"
                                            flex={1}
                                        />
                                    </HStack>
                                </Field.Root>

                                <Grid templateColumns="repeat(2, 1fr)" gap={4}>
                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Partition</Field.Label>
                                            <Input
                                                ref={partitionRef}
                                                defaultValue=""
                                                placeholder="Leave empty for default"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Nodes</Field.Label>
                                            <NumberInput.Root
                                                value={nodes}
                                                onValueChange={(details) => setNodes(details.value)}
                                                min={1}
                                                max={100}
                                                flex={1}
                                            >
                                                <NumberInput.Input />
                                            </NumberInput.Root>
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Tasks</Field.Label>
                                            <NumberInput.Root
                                                value={ntasks}
                                                onValueChange={(details) => setNtasks(details.value)}
                                                min={1}
                                                max={100}
                                                flex={1}
                                            >
                                                <NumberInput.Input />
                                            </NumberInput.Root>
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">CPUs per Task</Field.Label>
                                            <NumberInput.Root
                                                value={cpusPerTask}
                                                onValueChange={(details) => setCpusPerTask(details.value)}
                                                min={1}
                                                max={1024}
                                                flex={1}
                                            >
                                                <NumberInput.Input />
                                            </NumberInput.Root>
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">GPUs per Task</Field.Label>
                                            <Input
                                                ref={gpusPerTaskRef}
                                                placeholder="e.g. 1, 2"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Tasks per Node</Field.Label>
                                            <NumberInput.Root
                                                value={ntasksPerNode}
                                                onValueChange={(details) => setNtasksPerNode(details.value)}
                                                min={1}
                                                max={100}
                                                flex={1}
                                            >
                                                <NumberInput.Input />
                                            </NumberInput.Root>
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Memory</Field.Label>
                                            <Input
                                                ref={memRef}
                                                placeholder="e.g. 8G, 16GB"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Time Limit</Field.Label>
                                            <Input
                                                ref={timeLimitRef}
                                                placeholder="e.g. 02:00:00, 1-12:00:00"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Export</Field.Label>
                                            <Input
                                                ref={exportVarsRef}
                                                placeholder="e.g. ALL, NONE, VAR1,VAR2"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Node List</Field.Label>
                                            <Input
                                                ref={nodelistRef}
                                                defaultValue=""
                                                placeholder="e.g., cn-d[003-004]"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>

                                    <Field.Root gridColumn="1 / -1">
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Other Args</Field.Label>
                                            <Input
                                                value={extraArgs}
                                                onChange={(e) => setExtraArgs(e.target.value)}
                                                placeholder="e.g., --gpus=h100:4 --tmp=1000G"
                                                flex={1}
                                            />
                                        </HStack>
                                    </Field.Root>
                                </Grid>
                            </VStack>
                        </Card.Root>

                        {/* Exclusive and Dependency Section */}
                        <Card.Root
                            bg="var(--color-bg-card)"
                            borderWidth="1px"
                            borderColor="var(--color-border)"
                            borderRadius="lg"
                            boxShadow="sm"
                            p={4}
                        >
                            <VStack align="stretch" gap={4}>
                                <Field.Root>
                                    <HStack gap={3} align="center">
                                        <Field.Label minW="120px" mb={0} color="var(--color-text)">Exclusive</Field.Label>
                                        <Checkbox.Root checked={exclusive} onCheckedChange={(e) => setExclusive(!!e.checked)}>
                                            <Checkbox.HiddenInput />
                                            <Checkbox.Control />
                                            <Checkbox.Label color="var(--color-text)">Request exclusive access to nodes</Checkbox.Label>
                                        </Checkbox.Root>
                                    </HStack>
                                </Field.Root>

                                <Field.Root>
                                    <HStack gap={3} align="center">
                                        <Field.Label minW="120px" fontWeight="semibold" mb={0} color="var(--color-text)">Dependency</Field.Label>
                                        <NativeSelect.Root flex={1}>
                                            <NativeSelect.Field ref={dependencyEventRef}
                                                defaultValue=""
                                                placeholder="Select event"
                                            >
                                                <option value="after">After</option>
                                                <option value="afterok">After Ok</option>
                                                <option value="afterany">After Any</option>
                                                <option value="afterburstbuffer">After Burst Buffer</option>
                                                <option value="aftercorr">After Corr</option>
                                                <option value="afternotok">After Not Ok</option>
                                                <option value="singleton">Singleton</option>
                                            </NativeSelect.Field>
                                        </NativeSelect.Root>
                                        <NativeSelect.Root flex={1}>
                                            <NativeSelect.Field
                                                ref={dependencyJobRef}
                                                defaultValue=""
                                                placeholder="Select job"
                                            >
                                                {dependencyJobs.map((job) => (
                                                    <option key={job.job_id} value={job.job_id || ''}>
                                                        {job.job_id} - {job.name || job.job_name || 'Unnamed'} ({job.job_state?.[0] || 'Unknown'})
                                                    </option>
                                                ))}
                                            </NativeSelect.Field>
                                        </NativeSelect.Root>
                                    </HStack>
                                </Field.Root>
                            </VStack>
                        </Card.Root>

                        {/* Script Arguments Section */}
                        <Card.Root
                            bg="var(--color-bg-card)"
                            borderWidth="1px"
                            borderColor="var(--color-border)"
                            borderRadius="lg"
                            boxShadow="sm"
                            p={4}
                        >
                            <VStack align="stretch" gap={3}>
                                <HStack justify="space-between" align="center">
                                    <Heading size="sm" fontWeight="semibold" color="var(--color-text)">
                                        Script Arguments
                                    </Heading>
                                    <HStack gap={2}>
                                        <Button
                                            size="sm"
                                            variant="outline"
                                            onClick={applyScriptArgs}
                                            colorScheme="green"
                                            disabled={!scriptArgsDisplay || Object.keys(scriptArgsDisplay).length === 0}
                                            fontWeight="medium"
                                        >
                                            Apply to Script
                                        </Button>
                                    </HStack>
                                </HStack>

                                {scriptArgsDisplay && Object.keys(scriptArgsDisplay).length > 0 ? (
                                    <Box pl={3} borderLeft="2px solid" borderColor="var(--color-border)" id="script-args-container" key={JSON.stringify(scriptArgsDisplay)}>
                                        <VStack align="stretch" gap={2}>
                                            {Object.entries(scriptArgsDisplay).map(([varName, varValue]) => {
                                                const secretName = extractSecretName(varValue);
                                                const isSecret = secretName !== null;
                                                const status = secretName ? secretStatus[secretName] : undefined;

                                                return (
                                                    <HStack key={varName} gap={2}>
                                                        <Text minW="150px" fontSize="sm" fontWeight="medium" color="var(--color-text)">
                                                            {isSecret && <Icon as={LuLock} boxSize={3} mr={1} color="var(--color-text-muted)" />}
                                                            {varName}
                                                        </Text>
                                                        <Input
                                                            data-arg-name={varName}
                                                            defaultValue={varValue}
                                                            size="sm"
                                                            flex={1}
                                                            readOnly={isSecret}
                                                            opacity={isSecret ? 0.7 : 1}
                                                        />
                                                        {isSecret && (
                                                            status === 'loading' ? (
                                                                <Spinner size="sm" />
                                                            ) : status === 'ok' ? (
                                                                <Box as="span" title={`Secret "${secretName}" found`}>
                                                                    <Icon as={LuCheck} boxSize={4} color="green.500" />
                                                                </Box>
                                                            ) : status === 'missing' ? (
                                                                <Box as="span" title={`Secret "${secretName}" not found`}>
                                                                    <Icon as={LuX} boxSize={4} color="red.500" />
                                                                </Box>
                                                            ) : null
                                                        )}
                                                    </HStack>
                                                );
                                            })}
                                        </VStack>
                                    </Box>
                                ) : (
                                    <Box pl={3} borderLeft="2px solid" borderColor="var(--color-border)">
                                        <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">
                                            No export variables found. Variables will be extracted automatically from your script.
                                        </Text>
                                    </Box>
                                )}

                            </VStack>
                        </Card.Root>

                        {/* Files sent with the job */}
                        <AttachmentsCard files={attachments} onChange={setAttachments} />
                    </VStack>

                    {/* Right Column - Script Editor */}
                    <VStack align="stretch" gap={4} height="100%" overflow="hidden">
                        {/* Template Section */}
                        <Card.Root
                            bg="var(--color-bg-card)"
                            borderWidth="1px"
                            borderColor="var(--color-border)"
                            borderRadius="lg"
                            boxShadow="sm"
                            p={4}
                        >
                            <VStack align="stretch" gap={3}>
                                <Heading size="sm" fontWeight="semibold" color="var(--color-text)">
                                    Script Template
                                </Heading>
                                <Field.Root>
                                    <HStack gap={3} align="center">
                                        <Field.Label minW="100px" mb={0} color="var(--color-text)">Template</Field.Label>
                                        <VStack align="stretch" flex={1} gap={2}>
                                            <HStack gap={2}>
                                                <Box flex={1} minW={0}>
                                                    <AutocompleteInput
                                                        value={selectedTemplate}
                                                        onChange={setSelectedTemplate}
                                                        onSelect={handleTemplateSelect}
                                                        suggestions={templates || []}
                                                        placeholder="Select a template or enter custom name"
                                                        size="md"
                                                        width="100%"
                                                    />
                                                </Box>
                                                <Button
                                                    variant="outline"
                                                    onClick={handleSaveTemplate}
                                                    loading={saveTemplateMutation.isPending}
                                                    size="md"
                                                    fontWeight="medium"
                                                    flexShrink={0}
                                                >
                                                    Save Template
                                                </Button>
                                            </HStack>
                                        </VStack>
                                    </HStack>
                                    {selectedTemplate && (
                                        <Text fontSize="sm" color="var(--color-text-muted)" mt={1}>
                                            Template loaded: {selectedTemplate}
                                        </Text>
                                    )}
                                </Field.Root>
                            </VStack>
                        </Card.Root>

                        {/* Editor Section */}
                        <Card.Root
                            bg="var(--color-bg-card)"
                            borderWidth="1px"
                            borderColor="var(--color-border)"
                            borderRadius="lg"
                            boxShadow="sm"
                            flex="1"
                            overflow="hidden"
                            display="flex"
                            flexDirection="column"
                            minH={0}
                        >
                            <Box flex="1" display="flex" flexDirection="column" minH={0} overflow="hidden">
                                <Suspense fallback={
                                    <Box
                                        flex="1"
                                        display="flex"
                                        alignItems="center"
                                        justifyContent="center"
                                        borderWidth="1px"
                                        borderColor="var(--color-border)"
                                        borderRadius="md"
                                        bg="var(--color-bg-header)"
                                        minH="400px"
                                    >
                                        <Text color="var(--color-text)">Loading editor...</Text>
                                    </Box>
                                }>
                                    <Box flex="1" minH={0} overflow="hidden" display="flex" flexDirection="column">
                                        <MonacoEditor
                                            height="100%"
                                            value={initialData?.script || ""}
                                            onMount={(editor: MonacoCodeEditor) => {
                                                // eslint-disable-next-line react-hooks/immutability -- standard "store the imperative editor instance on mount" ref pattern. editorRef.current is read by several onClick handlers (Save Template, Submit, Save Scheduled, Apply Script Args) that appear earlier in this JSX tree, which is what the compiler is reacting to here; those are plain reads of an uncontrolled ref, not a React-owned value, so writing editorRef.current once here on mount is safe.
                                                editorRef.current = editor;
                                                if (initialData?.script) {
                                                    editor.setValue(initialData.script);
                                                    refreshScriptArgs();
                                                } else if (pendingEditorContent.current) {
                                                    editor.setValue(pendingEditorContent.current);
                                                    pendingEditorContent.current = null;
                                                    refreshScriptArgs();
                                                }
                                            }}
                                            onChange={() => refreshScriptArgs()}
                                        />
                                    </Box>
                                </Suspense>
                            </Box>
                        </Card.Root>
                    </VStack>
                </Grid>

            </VStack>
            {sshGate.dialog}
        </Box>
    );
};