/**
 * Sweep: turn the job of the submit page into a pipeline, one step per combination of argument values.
 *
 * Saving writes three files, all named after the sweep: the script as a template (`<name>.sh`, in the
 * cluster's folder), the Slurm settings of the form as a profile (`<cluster>/<name>`), and the pipeline
 * (`<name>`): jobs that run that script with that profile, the swept values in their `env`. The
 * arguments are in numbered steps (1 by default) that run in that order (step 0 PREPARE=1, then step 1
 * sweeping LR and BATCH_SIZE), each step's jobs in parallel or in sequence. Each job can take another profile of
 * the cluster (the pipeline, on the left of the form). "Save & run" also starts it and opens the run.
 */
import React, { useMemo, useState } from 'react';
import { Box, Button, Dialog, HStack, Input, NativeSelect, Text, VStack } from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { getSlurmProfiles, runPipelineTemplate, savePipelineToFile, saveSlurmProfile, saveSlurmTemplate } from '../api';
import { useBujangPaths } from '../context';
import { toaster } from '../toast';
import type { PipelineJob, PipelineNode, PipelineTemplatePayload, SlurmProfile } from '../types';
import { TYPE_COLOR, profileKey, profileLabel } from './PipelineEditor';

export type SweepMode = 'grid' | 'zip';

/** "0.1, 0.01 ,0.001" -> ["0.1", "0.01", "0.001"] */
export function parseValues(text: string): string[] {
    return text.split(',').map(v => v.trim()).filter(v => v !== '');
}

/**
 * The env of every job. grid: every combination; zip: the i-th value of each argument together (an
 * argument with one value goes with all of them). The arguments with one value are in every env too.
 */
export function sweepEnvs(values: Record<string, string[]>, mode: SweepMode): Record<string, string>[] | string {
    const names = Object.keys(values).filter(n => values[n].length > 0);
    if (mode === 'zip') {
        const lengths = new Set(names.map(n => values[n].length).filter(l => l > 1));
        if (lengths.size > 1) return `zip needs the same number of values for every swept argument (${[...lengths].join(', ')})`;
        const count = lengths.size ? [...lengths][0] : 1;
        return Array.from({ length: count }, (_, i) =>
            Object.fromEntries(names.map(n => [n, values[n].length > 1 ? values[n][i] : values[n][0]])));
    }
    let envs: Record<string, string>[] = [{}];
    for (const n of names) envs = envs.flatMap(env => values[n].map(v => ({ ...env, [n]: v })));
    return envs;
}

/** What tells a job of the sweep apart: its profile is kept under it when the values change */
const envKey = (env: Record<string, string>) => JSON.stringify(Object.entries(env).sort());

type GroupType = 'parallel' | 'sequential';

/** A step of the sweep: the jobs of its arguments, run side by side or one after the other */
export interface SweepStep {
    /** its number: the steps run in the order of their numbers */
    step: number;
    /** the arguments put in this step */
    own: string[];
    /** the arguments with several values in this step: they name its jobs */
    swept: string[];
    envs: Record<string, string>[];
}

/**
 * The steps of a sweep, in the order of their numbers. An argument in step k (`stepOf`, 1 when unset)
 * takes its values in step k and its value of `elsewhere` in the other steps. Each step makes its jobs
 * as `sweepEnvs` does.
 */
const DEFAULT_STEP = 1;

export function sweepSteps(
    values: Record<string, string[]>, stepOf: Record<string, number>, elsewhere: Record<string, string>, mode: SweepMode,
): SweepStep[] | string {
    const names = Object.keys(values);
    const of = (n: string) => stepOf[n] ?? DEFAULT_STEP;
    const used = [...new Set(names.map(of))].sort((a, b) => a - b);
    const steps: SweepStep[] = [];
    for (const step of used.length ? used : [DEFAULT_STEP]) {
        const own = names.filter(n => of(n) === step);
        const these = Object.fromEntries(names.map(n => [n,
            of(n) === step ? values[n] : parseValues(elsewhere[n] ?? '').slice(0, 1)]));
        const envs = sweepEnvs(these, mode);
        if (typeof envs === 'string') return used.length > 1 ? `step ${steps.length + 1}: ${envs}` : envs;
        steps.push({ step, own, swept: names.filter(n => these[n].length > 1), envs });
    }
    return steps;
}


const TYPE_LABEL: Record<GroupType | 'job', string> = { job: 'Job', parallel: 'Parallel', sequential: 'Sequential' };
const INDENT = 12;
const TAG = { w: '96px', h: '22px', fontSize: '11px', fontWeight: 'semibold' } as const;

/** The type of a row of the pipeline, as the pipeline editor shows it; a step can change it */
const TypeTag: React.FC<{ type: GroupType | 'job'; onChange?: (type: GroupType) => void }> = ({ type, onChange }) =>
    onChange && type !== 'job' ? (
        <NativeSelect.Root size="xs" w={TAG.w} flexShrink={0}>
            <NativeSelect.Field
                value={type}
                onChange={(e) => onChange(e.target.value as GroupType)}
                borderColor={TYPE_COLOR[type]}
                fontWeight={TAG.fontWeight}
                fontSize={TAG.fontSize}
                h={TAG.h}
                ps={1.5}
                pe={5}
                aria-label="Step type"
            >
                <option value="parallel">{TYPE_LABEL.parallel}</option>
                <option value="sequential">{TYPE_LABEL.sequential}</option>
            </NativeSelect.Field>
            <NativeSelect.Indicator boxSize="3" />
        </NativeSelect.Root>
    ) : (
        <Box
            w={TAG.w}
            flexShrink={0}
            border="1px solid"
            borderColor={TYPE_COLOR[type]}
            borderRadius="sm"
            px={1.5}
            h={TAG.h}
            lineHeight="20px"
            fontSize={TAG.fontSize}
            fontWeight={TAG.fontWeight}
            color="var(--color-text)"
        >
            {TYPE_LABEL[type]}
        </Box>
    );

/** A row of the pipeline tree: its marker ("1." in a sequential group, a dot in a parallel one), type, name, and what goes on the right */
const TreeRow: React.FC<{
    depth: number;
    marker?: string;
    type: GroupType | 'job';
    onType?: (type: GroupType) => void;
    name: string;
    title?: string;
    children?: React.ReactNode;
}> = ({ depth, marker, type, onType, name, title, children }) => (
    <HStack gap={2} h="30px" pl={`${depth * INDENT + 2}px`} pr={2} role="treeitem">
        <Text w="16px" flexShrink={0} whiteSpace="nowrap" textAlign="right" fontSize="xs" fontFamily="mono" color="var(--color-text-muted)">
            {marker}
        </Text>
        <TypeTag type={type} onChange={onType} />
        <Text flex={1} minW={0} truncate fontSize="sm" color="var(--color-text)" title={title ?? name}>{name}</Text>
        {children}
    </HStack>
);

/**
 * The resources of sbatch arguments, to compare a form with a profile: `--key value` as `--key=value`, in
 * any order, without the job name and the dependency (not resources)
 */
const resourcesOf = (sbatchArgs: string[]): string =>
    sbatchArgs
        .map(a => a.trim())
        .map(a => (a.startsWith('--') && /\s/.test(a) ? a.replace(/\s+/, '=') : a.replace(/\s+/, ' ')))
        .filter(a => a && !a.startsWith('--job-name') && !a.startsWith('--dependency'))
        .sort()
        .join('\n');

const NAME_RE = /^[A-Za-z0-9_.-]+$/;
const MANY_JOBS = 100;

interface SweepDialogProps {
    isOpen: boolean;
    onClose: () => void;
    cluster: string;
    /** what the submit page would submit, read when the sweep is saved */
    getScript: () => string;
    getSbatchArgs: () => string[];
    /** the profile picked on the submit page, if any: the jobs use it when the form still has its settings */
    profile?: SlurmProfile;
    /** the arguments as the form shows them now (name -> value) */
    args: Record<string, string>;
    /** default name: the template or job name */
    baseName: string;
    /** files attached on the submit page: a pipeline does not carry them */
    attachmentCount: number;
    /** runs `go` once the cluster has an ssh connection (the login dialog of the submit page, MFA) */
    ensureConnected: (cluster: string, go: () => void) => Promise<void>;
}

/** the message of an Error or of an ApiError ({message, status}, what the api helpers throw) */
const messageOf = (error: unknown): string =>
    (error as { message?: string } | null)?.message || String(error);

const SweepDialog: React.FC<SweepDialogProps> = ({
    isOpen, onClose, cluster, getScript, getSbatchArgs, profile, args, baseName, attachmentCount, ensureConnected,
}) => {
    const navigate = useNavigate();
    const paths = useBujangPaths();
    const [name, setName] = useState(`${baseName.replace(/\.sh$/, '') || 'job'}_sweep`);
    const [mode, setMode] = useState<SweepMode>('grid');
    // what the user typed per argument, the current value by default
    const [texts, setTexts] = useState<Record<string, string>>(() => ({ ...args }));
    // the step of each argument (1 by default) and its value in the other steps (the form's by default)
    const [stepOf, setStepOf] = useState<Record<string, number>>({});
    // what the step fields show (an empty one while typing keeps the step it had)
    const [stepTexts, setStepTexts] = useState<Record<string, string>>({});
    const [elsewhere, setElsewhere] = useState<Record<string, string>>(() => ({ ...args }));
    // parallel or sequential, per step, and of the group of the steps (guessed when unset)
    const [types, setTypes] = useState<Record<number, GroupType>>({});
    const [rootType, setRootType] = useState<GroupType | null>(null);
    // the profile of a job ("<step>:<envKey>" -> profile key), the Slurm settings of the form when unset
    const [chosen, setChosen] = useState<Record<string, string>>({});
    const { data: allProfiles = [] } = useQuery({
        queryKey: ['slurm-profiles'],
        queryFn: getSlurmProfiles,
        refetchOnWindowFocus: false,
        staleTime: 300000,
    });
    const [busy, setBusy] = useState(false);

    const values = useMemo(
        () => Object.fromEntries(Object.keys(args).map(n => [n, parseValues(texts[n] ?? args[n] ?? '')])),
        [args, texts],
    );
    const computed = useMemo(() => sweepSteps(values, stepOf, elsewhere, mode), [values, stepOf, elsewhere, mode]);
    const steps = typeof computed === 'string' ? [] : computed;
    const total = steps.reduce((n, s) => n + s.envs.length, 0);
    const issue =
        typeof computed === 'string' ? computed
        : !NAME_RE.test(name) ? 'the name may only have letters, digits, _ . -'
        : Object.keys(args).some(n => values[n].length === 0) ? 'every argument needs a value'
        : total < 2 ? 'give an argument several values (comma separated), or put arguments in other steps'
        : null;

    const script = `${name}.sh`;
    // the Slurm settings of the form: the profile picked on the submit page while they are its own,
    // else "custom", saved as the profile <cluster>/<name>
    const formArgs = useMemo(getSbatchArgs, [getSbatchArgs]);
    const sameAsProfile = !!profile && resourcesOf(formArgs) === resourcesOf(profile.sbatch_args);
    const customProfile = `${cluster}/${name}`;
    const formProfile = sameAsProfile ? profileKey(profile) : customProfile;
    // the other slurm profiles of the cluster: the steps of a pipeline run where their profile says
    const profiles = allProfiles.filter((p: SlurmProfile) =>
        (p.cluster || 'mila') === cluster && p.executor !== 'ssh' && profileKey(p) !== formProfile);
    const jobKey = (s: SweepStep, env: Record<string, string>) => `${s.step}:${envKey(env)}`;
    const profileOf = (s: SweepStep, env: Record<string, string>) => chosen[jobKey(s, env)] || formProfile;
    const allJobs = steps.flatMap(s => s.envs.map(env => ({ s, env })));
    const setAll = (profile: string) => setChosen(Object.fromEntries(allJobs.map(({ s, env }) => [jobKey(s, env), profile])));
    const shared = allJobs.length > 0 && allJobs.every(({ s, env }) => profileOf(s, env) === profileOf(allJobs[0].s, allJobs[0].env))
        ? profileOf(allJobs[0].s, allJobs[0].env) : '';
    const typeOf = (s: SweepStep): GroupType => types[s.step] ?? 'parallel';
    // the steps one after the other, unless the user says otherwise
    const mainType: GroupType = rootType ?? 'sequential';

    /** what names a job: its swept values, else the arguments of its step, else the script */
    const jobName = (s: SweepStep, env: Record<string, string>) =>
        s.swept.length ? s.swept.map(n => env[n]).join(' · ')
        : s.own.length ? s.own.map(n => `${n}=${env[n]}`).join(' ')
        : name;
    const stepName = (s: SweepStep) =>
        (steps.length === 1 ? 'sweep' : (s.swept.length ? s.swept : s.own).join('_') || `step${s.step}`).replace(/[^A-Za-z0-9._-]/g, '_');
    const labelOf = (s: SweepStep) => {
        const named = s.swept.length ? s.swept : s.own;
        return named.length ? `${name} ${named.map(n => `${n}={${n}}`).join(' ')}` : name;
    };

    const definition = (): PipelineNode => {
        const nodes = steps.map((s): PipelineNode => {
            const jobs = s.envs.map((env): PipelineJob => ({ type: 'job', script, profile: profileOf(s, env), env }));
            if (jobs.length === 1) return { ...jobs[0], label: labelOf(s) };
            return { type: typeOf(s), name: stepName(s), label: labelOf(s), jobs };
        });
        return nodes.length === 1 ? nodes[0] : { type: mainType, name: 'main', jobs: nodes };
    };

    const describe = () => steps.map((s, i) => {
        const what = s.swept.length ? `${mode === 'grid' ? 'every combination' : 'values paired'} of ${s.swept.join(', ')}` : s.own.map(n => `${n}=${values[n][0]}`).join(', ');
        return `${steps.length > 1 ? `step ${i + 1}: ` : ''}${what}${s.envs.length > 1 ? ` (${typeOf(s)})` : ''}`;
    }).join(mainType === 'sequential' ? ', then ' : '; side by side: ');

    const save = async (run: boolean) => {
        if (issue) return;
        setBusy(true);
        try {
            const saved = await saveSlurmTemplate({ name: `${cluster}/${script}`, content: getScript() });
            if (!saved.success) throw new Error(`saving the script: ${saved.error || 'failed'}`);
            // the Slurm settings of the form, when a job runs with them
            if (!sameAsProfile && allJobs.some(({ s, env }) => profileOf(s, env) === customProfile)) {
                const result = await saveSlurmProfile({ name, cluster, sbatch_args: formArgs });
                if (!result.success) throw new Error(`saving the profile: ${result.error || 'failed'}`);
            }
            const pipeline: PipelineTemplatePayload = {
                name,
                type: 'pipeline',
                description: `Sweep of ${baseName || script} (${describe()}), made from the submit page.`,
                definition: definition(),
                job_id: null,
            };
            const written = await savePipelineToFile(pipeline);
            if (written.error) throw new Error(`saving the pipeline: ${written.error}`);
            if (!run) {
                toaster.create({ title: 'Sweep saved', description: `Pipeline ${name}, ${total} jobs`, type: 'success', duration: 5000 });
                onClose();
                navigate(paths.pipelineDetails(name));
                return;
            }
            await ensureConnected(cluster, () => {
                runPipelineTemplate(name)
                    .then((started) => { onClose(); navigate(paths.pipelineDetails(name, started.run_id)); })
                    .catch((error) => toaster.create({ title: 'Sweep saved, not started', description: messageOf(error), type: 'error', duration: 8000 }));
            });
        } catch (error) {
            toaster.create({ title: 'Sweep not saved', description: messageOf(error), type: 'error', duration: 8000 });
        } finally {
            setBusy(false);
        }
    };

    const profileSelect = (value: string, onChange: (profile: string) => void, label: string, mixed = false) => (
        <NativeSelect.Root size="xs" w="190px" flexShrink={0} title={label}>
            <NativeSelect.Field value={value} onChange={(e) => onChange(e.target.value)} aria-label={label}>
                {mixed && !value && <option value="">mixed</option>}
                <option value={formProfile}>{sameAsProfile ? profileLabel(profile) : 'custom'}</option>
                {profiles.map(p => <option key={profileKey(p)} value={profileKey(p)}>{profileLabel(p)}</option>)}
            </NativeSelect.Field>
            <NativeSelect.Indicator boxSize="3" />
        </NativeSelect.Root>
    );

    const jobRows = (s: SweepStep, depth: number, sequential: boolean) => (
        <>
            {s.envs.slice(0, MANY_JOBS).map((env, j) => (
                <TreeRow
                    key={jobKey(s, env)}
                    depth={depth}
                    marker={sequential ? `${j + 1}.` : '•'}
                    type="job"
                    name={jobName(s, env)}
                    title={Object.entries(env).map(([k, v]) => `${k}=${v}`).join(' ')}
                >
                    {profileSelect(profileOf(s, env), (p) => setChosen({ ...chosen, [jobKey(s, env)]: p }), 'Resources')}
                </TreeRow>
            ))}
            {s.envs.length > MANY_JOBS && (
                <Text pl={`${depth * INDENT + 30}px`} fontSize="xs" color="var(--color-text-muted)">... {s.envs.length - MANY_JOBS} more</Text>
            )}
        </>
    );

    /** a step: its group (or its one job) at `depth` */
    const stepRows = (s: SweepStep, depth: number, marker?: string, right?: React.ReactNode) => {
        if (s.envs.length === 1) {
            const env = s.envs[0];
            return (
                <TreeRow key={s.step} depth={depth} marker={marker} type="job" name={jobName(s, env)}
                    title={Object.entries(env).map(([k, v]) => `${k}=${v}`).join(' ')}>
                    {profileSelect(profileOf(s, env), (p) => setChosen({ ...chosen, [jobKey(s, env)]: p }), 'Resources')}
                </TreeRow>
            );
        }
        return (
            <React.Fragment key={s.step}>
                <TreeRow depth={depth} marker={marker} type={typeOf(s)} onType={(t) => setTypes({ ...types, [s.step]: t })} name={stepName(s)}
                    title={`step ${s.step}`}>
                    {right}
                </TreeRow>
                {jobRows(s, depth + 1, typeOf(s) === 'sequential')}
            </React.Fragment>
        );
    };
    const allSelect = allJobs.length > 1 ? profileSelect(shared, setAll, 'Resources of every job', true) : undefined;

    const setStep = (n: string, text: string) => {
        setStepTexts({ ...stepTexts, [n]: text });
        if (/^\d+$/.test(text.trim())) setStepOf({ ...stepOf, [n]: Number(text) });
    };

    return (
        <Dialog.Root open={isOpen} onOpenChange={(details) => { if (!details.open) onClose(); }} size="cover">
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content className="bujang-dialog" maxW="1200px" h="min(760px, 90vh)" display="flex" flexDirection="column">
                    <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                        <Dialog.Title fontSize="md" color="var(--color-text)">Sweep: a pipeline from this job</Dialog.Title>
                    </Dialog.Header>
                    <Dialog.Body p={0} flex={1} minH={0} display="flex">
                        <Box w="480px" flexShrink={0} borderRight="1px solid" borderColor="var(--color-border)" overflowY="auto" py={1} role="tree">
                            {steps.length > 1 ? (
                                <>
                                    <TreeRow
                                        depth={0}
                                        type={mainType}
                                        onType={setRootType}
                                        name="main"
                                        title={mainType === 'sequential' ? 'the steps run one after the other' : 'the steps run side by side'}
                                    >
                                        {allSelect}
                                    </TreeRow>
                                    {steps.map((s, i) => stepRows(s, 1, mainType === 'sequential' ? `${i + 1}.` : '•'))}
                                </>
                            ) : steps.length === 1 ? (
                                stepRows(steps[0], 0, undefined, allSelect)
                            ) : (
                                <Text pl="30px" py={1} fontSize="xs" color="var(--color-text-muted)">no job yet</Text>
                            )}
                        </Box>
                        <VStack flex={1} minW={0} p={4} overflowY="auto" align="stretch" gap={4}>
                            <HStack gap={3}>
                                <Text minW="90px" fontSize="sm" color="var(--color-text)">Name</Text>
                                <Input size="sm" value={name} onChange={(e) => setName(e.target.value)} />
                            </HStack>
                            <HStack gap={3}>
                                <Text minW="90px" fontSize="sm" color="var(--color-text)">Values</Text>
                                <NativeSelect.Root size="sm">
                                    <NativeSelect.Field value={mode} onChange={(e) => setMode(e.target.value as SweepMode)}>
                                        <option value="grid">Grid: every combination</option>
                                        <option value="zip">Zip: the i-th values together</option>
                                    </NativeSelect.Field>
                                    <NativeSelect.Indicator />
                                </NativeSelect.Root>
                            </HStack>

                            <VStack align="stretch" gap={2}>
                                <Text fontSize="sm" fontWeight="semibold" color="var(--color-text)">Arguments</Text>
                                <Text fontSize="xs" color="var(--color-text-muted)">
                                    Comma separated values: an argument with several values is swept, the others keep one value.
                                    The steps run in the order of their numbers: give PREPARE the step 0 to run it before the
                                    others (step 1). An argument takes its values in its own step and its value under "other
                                    steps" in the rest. Change how the steps and their jobs run on the left.
                                </Text>
                                {Object.keys(args).length === 0 && (
                                    <Text fontSize="sm" fontStyle="italic" color="var(--color-text-muted)">
                                        The script has no arguments (<code>export NAME=value</code> lines of its <code># ---- Arguments</code> section).
                                    </Text>
                                )}
                                {Object.keys(args).length > 0 && (
                                    <HStack gap={2} fontSize="xs" color="var(--color-text-muted)">
                                        <Text w="56px" flexShrink={0}>Step</Text>
                                        <Text minW="150px">Argument</Text>
                                        <Text flex={1}>Values</Text>
                                        <Text w="110px" flexShrink={0} visibility={steps.length > 1 ? 'visible' : 'hidden'}>Other steps</Text>
                                    </HStack>
                                )}
                                {Object.keys(args).map(n => (
                                    <HStack key={n} gap={2}>
                                        <Input
                                            size="sm"
                                            w="56px"
                                            flexShrink={0}
                                            type="number"
                                            min={0}
                                            step={1}
                                            textAlign="center"
                                            value={stepTexts[n] ?? String(stepOf[n] ?? DEFAULT_STEP)}
                                            onChange={(e) => setStep(n, e.target.value)}
                                            onBlur={() => setStepTexts({ ...stepTexts, [n]: String(stepOf[n] ?? DEFAULT_STEP) })}
                                            aria-label={`Step of ${n}`}
                                        />
                                        <Text minW="150px" fontSize="sm" fontWeight="medium" color="var(--color-text)" truncate title={n}>{n}</Text>
                                        <Input size="sm" flex={1} minW="80px" value={texts[n] ?? ''} onChange={(e) => setTexts({ ...texts, [n]: e.target.value })} />
                                        <Text minW="56px" fontSize="xs" color="var(--color-text-muted)" textAlign="right">
                                            {values[n].length > 1 ? `${values[n].length} values` : ''}
                                        </Text>
                                        <Input
                                            size="sm"
                                            w="110px"
                                            flexShrink={0}
                                            placeholder="other steps"
                                            title="Its value in the other steps"
                                            visibility={steps.length > 1 ? 'visible' : 'hidden'}
                                            value={elsewhere[n] ?? ''}
                                            onChange={(e) => setElsewhere({ ...elsewhere, [n]: e.target.value })}
                                        />
                                    </HStack>
                                ))}
                            </VStack>

                            <Box borderTop="1px solid" borderColor="var(--color-border)" pt={3}>
                                <Text fontSize="sm" color="var(--color-text)">
                                    {total} job{total === 1 ? '' : 's'}
                                    {steps.length > 1 ? ` in ${steps.length} steps, ${mainType === 'sequential' ? 'one after the other' : 'side by side'}` : steps[0] && steps[0].envs.length > 1 ? ` in ${typeOf(steps[0])}` : ''}
                                    {total > MANY_JOBS && <Text as="span" color="orange.500"> (that is a lot)</Text>}
                                </Text>
                                <Text fontSize="xs" color="var(--color-text-muted)" mt={2}>
                                    {sameAsProfile ? (
                                        <>Saves the script as <code>{name}.sh</code> and the pipeline <code>{name}</code> (both replaced if they exist).</>
                                    ) : (
                                        <>
                                            Saves the script as <code>{name}.sh</code>, the Slurm settings of the form ("custom") as the profile{' '}
                                            <code>{customProfile}</code> (when a job uses them) and the pipeline <code>{name}</code> (all three replaced if they exist).
                                        </>
                                    )}
                                </Text>
                                {attachmentCount > 0 && (
                                    <Text fontSize="xs" color="orange.500" mt={1}>
                                        The {attachmentCount} attached file{attachmentCount === 1 ? '' : 's'} are not sent: a pipeline step has no attachments.
                                    </Text>
                                )}
                            </Box>
                        </VStack>
                    </Dialog.Body>
                    <Dialog.Footer py={3} px={4} borderTop="1px solid" borderColor="var(--color-border)">
                        {issue && <Text fontSize="sm" color="var(--color-text-muted)" mr="auto">{issue}</Text>}
                        <Button variant="ghost" size="sm" onClick={onClose} color="var(--color-text)">Cancel</Button>
                        <Button variant="outline" size="sm" onClick={() => save(false)} disabled={!!issue} loading={busy}>
                            Save pipeline
                        </Button>
                        <Button
                            size="sm"
                            onClick={() => save(true)}
                            disabled={!!issue}
                            loading={busy}
                            bg="var(--color-primary)"
                            color="var(--color-primary-text)"
                            _hover={{ bg: 'var(--color-primary-hover)' }}
                        >
                            Save &amp; run
                        </Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};

export default SweepDialog;
