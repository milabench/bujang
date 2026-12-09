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
    Dialog,
    Code,
    IconButton,
} from '@chakra-ui/react';
import { LuCheck, LuX, LuLock, LuCalendar, LuPaperclip, LuChevronDown, LuChevronUp, LuBookOpen, LuWorkflow, LuPanelLeftClose, LuPanelLeftOpen, LuSave } from 'react-icons/lu';
import { toaster } from '../toast';
import { MonacoEditor } from '../components/MonacoEditor';
import type { MonacoCodeEditor } from '../components/MonacoEditor';
import AutocompleteInput from '../components/AutocompleteInput';
import SweepDialog from './SweepDialog';
import ScheduleDialog from './ScheduleDialog';
import { useSshConnectGate } from '../components/SshConnectDialog';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import {
    submitSlurmJob,
    getSlurmTemplateContent,
    saveSlurmProfile,
    saveSlurmTemplate,
    testSlurmSecret,
    createScheduledJob,
    fileToAttachment,
    getJobEnvironment,
    getProjects,
} from '../api';
import { BujangSlot } from '../extensions';
import type { SlurmProfile, SlurmJob, ApiError, ScheduledJob, JobEnvironment, SlurmJobSubmitResponse } from '../types';

const formatSize = (n: number) =>
    n < 1024 ? `${n} B` : n < 1024 ** 2 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 ** 2).toFixed(1)} MB`;

/** Name of an attached file in input/: its path inside a picked folder, else its name */
const attachmentName = (file: File) => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;

const ENV_VIEW_KEY = 'bujang-submit-env-view';
// the job environment card: collapsed (only its title) unless opened, as last left
const ENV_OPEN_KEY = 'bujang-submit-env-open';

/**
 * What the job finds in its environment: the BUJANG_* variables resolved for the cluster and the job's
 * label (or job name), as a table, or the job folder as a tree.
 */
const EnvironmentCard: React.FC<{ cluster: string; name: string }> = ({ cluster, name }) => {
    const [view, setView] = useState<'table' | 'tree'>(() => {
        try { return localStorage.getItem(ENV_VIEW_KEY) === 'tree' ? 'tree' : 'table'; } catch { return 'table'; }
    });
    const choose = (v: 'table' | 'tree') => {
        try { localStorage.setItem(ENV_VIEW_KEY, v); } catch { /* this page only */ }
        setView(v);
    };
    const [open, setOpen] = useState<boolean>(() => {
        try { return localStorage.getItem(ENV_OPEN_KEY) === '1'; } catch { return false; }
    });
    const toggleOpen = (on: boolean) => {
        try { localStorage.setItem(ENV_OPEN_KEY, on ? '1' : '0'); } catch { /* this page only */ }
        setOpen(on);
    };
    const { data, error } = useQuery<JobEnvironment, ApiError>({
        queryKey: ['bujang-job-environment', cluster, name],
        queryFn: () => getJobEnvironment(cluster, name),
        enabled: !!cluster && open,
        staleTime: 60_000,
        placeholderData: (previous) => previous,
        retry: false,
    });
    const known = { submission: 'at submission', run: 'when the job runs', pipeline: 'pipeline steps' } as const;
    return (
        <Card.Root bg="var(--color-bg-card)" borderWidth="1px" borderColor="var(--color-border)" borderRadius="lg" boxShadow="sm" p={4}>
            <VStack align="stretch" gap={3}>
                <HStack justify="space-between" align="center">
                    <HStack gap={2}>
                        <Icon color="var(--color-text-muted)"><LuBookOpen /></Icon>
                        <Heading size="sm" fontWeight="semibold" color="var(--color-text)">Job environment</Heading>
                    </HStack>
                    <HStack gap={2}>
                    {open && <HStack gap={0} borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" overflow="hidden">
                        {(['table', 'tree'] as const).map(v => (
                            <Button key={v} size="xs" variant={view === v ? 'solid' : 'ghost'} borderRadius={0}
                                bg={view === v ? 'var(--color-primary)' : undefined}
                                color={view === v ? 'var(--color-primary-text)' : 'var(--color-text-muted)'}
                                onClick={() => choose(v)} aria-pressed={view === v}>
                                {v === 'table' ? 'Variables' : 'Folder'}
                            </Button>
                        ))}
                    </HStack>}
                    <Button
                        variant="ghost"
                        size="xs"
                        onClick={() => toggleOpen(!open)}
                        aria-expanded={open}
                        color="var(--color-text-muted)"
                        title={open ? 'Hide the job environment' : 'Show the BUJANG_* variables and the job folder'}
                    >
                        {open ? <LuChevronUp /> : <LuChevronDown />}
                        {open ? 'Less' : 'Show'}
                    </Button>
                    </HStack>
                </HStack>
                {open && <>
                <Text fontSize="xs" color="var(--color-text-muted)">
                    Set by bujang in the <code># {'{START}'}</code> block. Values for a job of <b>{cluster}</b>
                    {data ? <> named <code>{data.job_id}</code> (its last 8 characters are drawn at submission)</> : null}.
                </Text>
                {error ? <Text fontSize="sm" color="var(--color-status-failed)">{error.message}</Text> : !data ? <Spinner size="sm" /> : view === 'table' ? (
                    <Box as="table" width="100%" fontSize="xs" css={{ '& td': { padding: '4px 8px 4px 0', verticalAlign: 'top' } }}>
                        <tbody>
                            {data.variables.map(v => (
                                <tr key={v.name} title={v.description}>
                                    <td><Text as="span" fontFamily="mono" fontWeight="semibold" color="var(--color-text)">${v.name}</Text></td>
                                    <td>
                                        <Text fontFamily="mono" color="var(--color-text)" wordBreak="break-all">{v.value ?? '—'}</Text>
                                        <Text color="var(--color-text-muted)">{v.description} · {known[v.known]}</Text>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </Box>
                ) : (
                    <Box as="pre" fontFamily="mono" fontSize="xs" p={3} borderRadius="md" bg="var(--color-bg-stripe)" color="var(--color-text)" overflowX="auto" m={0}>
                        {data.tree.join('\n')}
                    </Box>
                )}
                </>}
            </VStack>
        </Card.Root>
    );
};

/**
 * Files sent with the job: copied to <job folder>/input/ on the cluster before the job starts,
 * the script finds them in $BUJANG_INPUT_DIR. A section of the Script Arguments card.
 */
const AttachmentsSection: React.FC<{ files: File[]; onChange: (files: File[]) => void }> = ({ files, onChange }) => {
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
        <VStack align="stretch" gap={3} borderTop="1px solid" borderColor="var(--color-border)" pt={4}>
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
                them from <code>$BUJANG_INPUT_DIR</code> and writes its results to <code>$BUJANG_OUTPUT_DIR</code>.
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
    );
};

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
    cluster?: string;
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

const SLURM_OPEN_KEY = 'bujang-submit-slurm-open';
// the left column (Slurm, arguments, files) hidden: the script editor takes the whole width
const LEFT_HIDDEN_KEY = 'bujang-submit-left-hidden';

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
    /** after a successful submission, in place of onClose (e.g. open the logs of the new job) */
    onSubmitted?: (result: SlurmJobSubmitResponse) => void;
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
    onSubmitted,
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
    const [selectedCluster, setSelectedCluster] = useState<string>(initialData?.cluster || urlSelection.cluster || 'mila');

    // Controlled state for NumberInput components
    const [nodes, setNodes] = useState<string>('');
    const [ntasks, setNtasks] = useState<string>('');
    const [cpusPerTask, setCpusPerTask] = useState<string>('');
    const [ntasksPerNode, setNtasksPerNode] = useState<string>('');
    const [exclusive, setExclusive] = useState<boolean>(false);
    // the job name as last left (the job environment card names its example job after it)
    const [jobNameValue, setJobNameValue] = useState<string>(initialData?.job_name || 'bujang_job');
    // the Slurm card: open (arguments and dependency shown) or only the cluster and the profile
    const [slurmOpen, setSlurmOpen] = useState<boolean>(() => {
        try { return localStorage.getItem(SLURM_OPEN_KEY) !== '0'; } catch { return true; }
    });
    const toggleSlurmOpen = (on: boolean) => {
        try { localStorage.setItem(SLURM_OPEN_KEY, on ? '1' : '0'); } catch { /* this page only */ }
        setSlurmOpen(on);
    };
    const [leftHidden, setLeftHidden] = useState<boolean>(() => {
        try { return localStorage.getItem(LEFT_HIDDEN_KEY) === '1'; } catch { return false; }
    });
    const toggleLeftHidden = () => {
        const next = !leftHidden;
        try { localStorage.setItem(LEFT_HIDDEN_KEY, next ? '1' : '0'); } catch { /* this page only */ }
        setLeftHidden(next);
    };
    // sbatch arguments without a form field (--gpus, --tmp, ...), space separated
    const [extraArgs, setExtraArgs] = useState<string>('');

    // Files sent with the job (input/ of the job folder)
    const [attachments, setAttachments] = useState<File[]>([]);
    // Sweep dialog: the arguments of the form when it was opened (null: closed)
    const [sweepArgs, setSweepArgs] = useState<Record<string, string> | null>(null);

    // Script arguments edited but not applied to the script when Submit was clicked (null: no question)
    const [unappliedArgs, setUnappliedArgs] = useState<string[] | null>(null);

    // Schedule dialog (name and cron expression)
    const [scheduleOpen, setScheduleOpen] = useState(false);

    // a registered project: the job folder is linked into its repository (?project=<name> picks one)
    const { data: projectsInfo } = useQuery({ queryKey: ['bujang-projects'], queryFn: getProjects, staleTime: 60_000, retry: false });
    const projectNames = useMemo(() => (projectsInfo?.projects ?? []).map(p => p.name), [projectsInfo]);
    const [project, setProject] = useState<string>(() => (syncUrl ? searchParams.get('project') : null) || '');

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
            if (onSubmitted) onSubmitted(data);
            else if (onClose) onClose();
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
            setScheduleOpen(false);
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
        // a script of a project ("<project>:<name>"): the job goes with that project
        const owner = templateName.includes(':') ? templateName.split(':')[0] : '';
        if (owner && projectNames.includes(owner)) setProject(owner);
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

    // the script arguments whose input differs from the value the script exports: only the script is
    // submitted, so these edits would be lost
    const _unappliedScriptArgs = (): string[] => {
        const inScript = parseExportVariables(editorRef.current?.getValue() || '', true);
        return Object.entries(_collectScriptArgs())
            .filter(([name, value]) => name in inScript && inScript[name] !== value)
            .map(([name]) => name);
    };

    const handleSubmitJob = async () => {
        const unapplied = _unappliedScriptArgs();
        if (unapplied.length > 0) {
            setUnappliedArgs(unapplied);
            return;
        }
        await doSubmitJob();
    };

    const doSubmitJob = async () => {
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
            // the template the script came from: the Overview layout saved for it applies to the job
            template: selectedTemplate.trim() || undefined,
            cluster: selectedCluster,
            sbatch_args: _collectSbatchArgs(),
            script_args: _collectScriptArgs(),
            files,
            project: project || undefined,
        };
        // a cluster without an open ssh connection (MFA): log in first, then submit
        await sshGate.ensure(selectedCluster, () => submitJobMutation.mutate(request));
    };

    const handleSaveScheduled = (name: string, cron: string) => {
        const script = editorRef.current?.getValue() || '';
        if (!script.trim()) {
            toaster.create({ title: 'Script content required', type: 'warning', duration: 3000 });
            return;
        }
        const templateName = selectedTemplate.trim();
        saveScheduledMutation.mutate({
            name,
            cron_expression: cron,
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
                    <HStack gap={2} flexShrink={0}>
                        <IconButton
                            aria-label={leftHidden ? 'Show the Slurm options' : 'Hide the Slurm options'}
                            title={leftHidden ? 'Show the Slurm options, the script arguments and the files' : 'Hide the left column: the script takes the whole width'}
                            variant="ghost"
                            size="sm"
                            onClick={toggleLeftHidden}
                            aria-pressed={leftHidden}
                        >
                            {leftHidden ? <LuPanelLeftOpen /> : <LuPanelLeftClose />}
                        </IconButton>
                        <Heading size="lg" fontWeight="bold" color="var(--color-text)">
                            {initialData ? 'Edit & Resubmit Job' : 'Submit New Job'}
                        </Heading>
                    </HStack>

                    <HStack gap={2} flex={1} justify="flex-end" minW={0} flexWrap="wrap">
                        {/* resubmitting one job: no schedule nor sweep */}
                        {!initialData && (
                            <>
                                <Button
                                    variant="outline"
                                    onClick={() => setScheduleOpen(true)}
                                    fontWeight="medium"
                                    size="sm"
                                    flexShrink={0}
                                >
                                    <LuCalendar /> Schedule
                                </Button>
                                <Button
                                    variant="outline"
                                    onClick={() => setSweepArgs(_collectScriptArgs())}
                                    fontWeight="medium"
                                    size="sm"
                                    flexShrink={0}
                                    title="Make a pipeline out of this job: one job per combination of argument values"
                                >
                                    <LuWorkflow /> Sweep
                                </Button>
                            </>
                        )}
                        {projectNames.length > 0 && (
                            <NativeSelect.Root size="sm" w="200px" flexShrink={0} title="Link the job folder into the repository of a project">
                                <NativeSelect.Field
                                    value={project}
                                    onChange={(e) => setProject(e.target.value)}
                                    bg="var(--color-input-bg)"
                                    borderColor="var(--color-input-border)"
                                    color="var(--color-text)"
                                >
                                    <option value="">no project</option>
                                    {projectNames.map(name => <option key={name} value={name}>project: {name}</option>)}
                                </NativeSelect.Field>
                                <NativeSelect.Indicator />
                            </NativeSelect.Root>
                        )}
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

                {/* minmax(0, 1fr): a wide field does not push its column past the screen */}
                <Grid templateColumns={leftHidden ? 'minmax(0, 1fr)' : 'repeat(2, minmax(0, 1fr))'} gap={6} width="100%" flex="1" overflow="hidden">
                    {/* Left Column - Slurm Options; hidden, not unmounted: the fields keep what was typed */}
                    <VStack align="stretch" gap={4} overflowY="auto" pr={2} display={leftHidden ? 'none' : 'flex'}>
                        {/* Slurm: profile (always shown), then arguments and dependency (collapsible) */}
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
                                        Slurm
                                    </Heading>
                                    <Button
                                        variant="ghost"
                                        size="xs"
                                        onClick={() => toggleSlurmOpen(!slurmOpen)}
                                        aria-expanded={slurmOpen}
                                        color="var(--color-text-muted)"
                                        title={slurmOpen ? 'Show only the cluster and the profile' : 'Show the Slurm arguments and the dependency'}
                                    >
                                        {slurmOpen ? <LuChevronUp /> : <LuChevronDown />}
                                        {slurmOpen ? 'Less' : 'Arguments'}
                                    </Button>
                                </HStack>
                                {/* narrow column: the profile goes under the cluster instead of out of the card */}
                                <HStack gap={4} rowGap={3} align="center" flexWrap="wrap">
                                    <HStack gap={2} align="center" flex="1 1 140px" minW="140px">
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
                                                    <option value={selectedCluster}>{selectedCluster}</option>
                                                )}
                                            </NativeSelect.Field>
                                        </NativeSelect.Root>
                                    </HStack>
                                    <HStack gap={2} align="center" flex="2 1 260px" minW={0}>
                                        <Text fontSize="sm" fontWeight="medium" color="var(--color-text)" whiteSpace="nowrap">Profile:</Text>
                                        <Box flex={1} minW="80px">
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
                                            title="Save the Slurm settings of this form as a profile"
                                        >
                                            <LuSave /> Save
                                        </Button>
                                    </HStack>
                                </HStack>
                                {/* hidden, not unmounted: the fields keep what was typed */}
                                <VStack align="stretch" gap={4} display={slurmOpen ? 'flex' : 'none'} pt={3} borderTopWidth="1px" borderColor="var(--color-border)">
                                    <Text fontSize="xs" fontWeight="semibold" textTransform="uppercase" letterSpacing="wider" color="var(--color-text-muted)">Arguments</Text>

                                    <Field.Root>
                                        <HStack gap={3} align="center">
                                            <Field.Label minW="120px" mb={0} color="var(--color-text)">Job Name</Field.Label>
                                            <Input
                                                ref={jobNameRef}
                                                defaultValue={initialData?.job_name || "bujang_job"}
                                                onBlur={(e) => setJobNameValue(e.target.value)}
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
                                    <Text fontSize="xs" fontWeight="semibold" textTransform="uppercase" letterSpacing="wider" color="var(--color-text-muted)">Options and dependency</Text>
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
                            </VStack>
                        </Card.Root>

                        {/* Script Arguments and Attached files: one card, two sections */}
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

                                {/* Files sent with the job */}
                                <AttachmentsSection files={attachments} onChange={setAttachments} />
                            </VStack>
                        </Card.Root>

                        <EnvironmentCard cluster={selectedCluster} name={jobNameValue} />
                        <BujangSlot slot="submit.left" cluster={selectedCluster} />
                    </VStack>

                    {/* Right Column - Script Editor */}
                    <VStack align="stretch" gap={4} height="100%" overflow="hidden">
                        <BujangSlot slot="submit.right" cluster={selectedCluster} />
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
            {scheduleOpen && (
                <ScheduleDialog
                    onClose={() => setScheduleOpen(false)}
                    onSave={handleSaveScheduled}
                    isSaving={saveScheduledMutation.isPending}
                    baseName={selectedTemplate.trim() || jobNameRef.current?.value || ''}
                />
            )}
            {sweepArgs && (
                <SweepDialog
                    isOpen
                    onClose={() => setSweepArgs(null)}
                    cluster={selectedCluster}
                    getScript={() => editorRef.current?.getValue() || ''}
                    getSbatchArgs={_collectSbatchArgs}
                    profile={clusterProfiles.find(p => p.name === selectedProfile.trim())}
                    args={sweepArgs}
                    baseName={selectedTemplate.trim() || jobNameRef.current?.value || ''}
                    attachmentCount={attachments.length}
                    ensureConnected={sshGate.ensure}
                />
            )}
            {unappliedArgs && (
                <Dialog.Root open onOpenChange={(details) => { if (!details.open) setUnappliedArgs(null); }} size="sm">
                    <Dialog.Backdrop />
                    <Dialog.Positioner>
                        <Dialog.Content className="bujang-dialog">
                            <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                                <Dialog.Title fontSize="md" color="var(--color-text)">Apply the script arguments?</Dialog.Title>
                            </Dialog.Header>
                            <Dialog.Body px={4} py={4}>
                                <VStack align="stretch" gap={2}>
                                    <Text fontSize="sm" color="var(--color-text)">
                                        These arguments were changed but not applied to the script: the job runs the
                                        script as it is in the editor.
                                    </Text>
                                    <HStack gap={2} wrap="wrap">
                                        {unappliedArgs.map(name => <Code key={name} fontSize="xs">{name}</Code>)}
                                    </HStack>
                                </VStack>
                            </Dialog.Body>
                            <Dialog.Footer px={4} py={3} borderTop="1px solid" borderColor="var(--color-border)" gap={2}>
                                <Button size="sm" variant="ghost" onClick={() => setUnappliedArgs(null)}>Cancel</Button>
                                <Button
                                    size="sm"
                                    variant="outline"
                                    onClick={() => { setUnappliedArgs(null); void doSubmitJob(); }}
                                >
                                    Submit without them
                                </Button>
                                <Button
                                    size="sm"
                                    bg="var(--color-primary)"
                                    color="var(--color-primary-text)"
                                    _hover={{ bg: 'var(--color-primary-hover)' }}
                                    onClick={() => { applyScriptArgs(); setUnappliedArgs(null); void doSubmitJob(); }}
                                >
                                    Apply and submit
                                </Button>
                            </Dialog.Footer>
                        </Dialog.Content>
                    </Dialog.Positioner>
                </Dialog.Root>
            )}
            {sshGate.dialog}
        </Box>
    );
};