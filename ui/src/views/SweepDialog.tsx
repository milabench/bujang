/**
 * Sweep: turn the job of the submit page into a pipeline, one parallel step per combination of
 * argument values.
 *
 * Saving writes three files, all named after the sweep: the script as a template (`<name>.sh`, in the
 * cluster's folder), the Slurm settings of the form as a profile (`<cluster>/<name>`), and the pipeline
 * (`<name>`): a parallel group whose jobs run that script with that profile, the swept values in their
 * `env`. "Save & run" also starts it and opens the run.
 */
import React, { useMemo, useState } from 'react';
import { Box, Button, Dialog, HStack, Input, NativeSelect, Text, VStack } from '@chakra-ui/react';
import { useNavigate } from 'react-router-dom';
import { runPipelineTemplate, savePipelineToFile, saveSlurmProfile, saveSlurmTemplate } from '../api';
import { useBujangPaths } from '../context';
import { toaster } from '../toast';
import type { PipelineJob, PipelineTemplatePayload } from '../types';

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

const NAME_RE = /^[A-Za-z0-9_.-]+$/;
const MANY_JOBS = 100;

interface SweepDialogProps {
    isOpen: boolean;
    onClose: () => void;
    cluster: string;
    /** what the submit page would submit, read when the sweep is saved */
    getScript: () => string;
    getSbatchArgs: () => string[];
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
    isOpen, onClose, cluster, getScript, getSbatchArgs, args, baseName, attachmentCount, ensureConnected,
}) => {
    const navigate = useNavigate();
    const paths = useBujangPaths();
    const [name, setName] = useState(`${baseName.replace(/\.sh$/, '') || 'job'}_sweep`);
    const [mode, setMode] = useState<SweepMode>('grid');
    // what the user typed per argument, the current value by default
    const [texts, setTexts] = useState<Record<string, string>>(() => ({ ...args }));
    const [busy, setBusy] = useState(false);

    const values = useMemo(
        () => Object.fromEntries(Object.keys(args).map(n => [n, parseValues(texts[n] ?? args[n] ?? '')])),
        [args, texts],
    );
    const swept = Object.keys(values).filter(n => values[n].length > 1);
    const envs = sweepEnvs(values, mode);
    const issue =
        typeof envs === 'string' ? envs
        : !NAME_RE.test(name) ? 'the name may only have letters, digits, _ . -'
        : swept.length === 0 ? 'give at least one argument several values (comma separated)'
        : Object.keys(args).some(n => values[n].length === 0) ? 'every argument needs a value'
        : null;
    const jobs = typeof envs === 'string' ? [] : envs;

    const save = async (run: boolean) => {
        if (issue) return;
        setBusy(true);
        try {
            const script = `${name}.sh`;
            const profile = `${cluster}/${name}`;
            for (const [what, result] of [
                ['script', await saveSlurmTemplate({ name: `${cluster}/${script}`, content: getScript() })],
                ['profile', await saveSlurmProfile({ name, cluster, sbatch_args: getSbatchArgs() })],
            ] as const) {
                if (!result.success) throw new Error(`saving the ${what}: ${result.error || 'failed'}`);
            }
            const pipeline: PipelineTemplatePayload = {
                name,
                type: 'pipeline',
                description: `Sweep of ${baseName || script} (${mode === 'grid' ? 'every combination' : 'values paired'} of ${swept.join(', ')}), made from the submit page.`,
                definition: {
                    type: 'parallel',
                    name: 'sweep',
                    label: `${name} ${swept.map(n => `${n}={${n}}`).join(' ')}`,
                    jobs: jobs.map((env): PipelineJob => ({ type: 'job', script, profile, env })),
                },
                job_id: null,
            };
            const saved = await savePipelineToFile(pipeline);
            if (saved.error) throw new Error(`saving the pipeline: ${saved.error}`);
            if (!run) {
                toaster.create({ title: 'Sweep saved', description: `Pipeline ${name}, ${jobs.length} jobs`, type: 'success', duration: 5000 });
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

    return (
        <Dialog.Root open={isOpen} onOpenChange={(details) => { if (!details.open) onClose(); }} size="lg">
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content>
                    <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                        <Dialog.Title fontSize="md" color="var(--color-text)">Sweep: a pipeline from this job</Dialog.Title>
                    </Dialog.Header>
                    <Dialog.Body px={4} py={4}>
                        <VStack align="stretch" gap={4}>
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
                                </Text>
                                {Object.keys(args).length === 0 && (
                                    <Text fontSize="sm" fontStyle="italic" color="var(--color-text-muted)">
                                        The script has no arguments (<code>export NAME=value</code> lines of its <code># ---- Arguments</code> section).
                                    </Text>
                                )}
                                {Object.keys(args).map(n => (
                                    <HStack key={n} gap={2}>
                                        <Text minW="150px" fontSize="sm" fontWeight="medium" color="var(--color-text)">{n}</Text>
                                        <Input size="sm" flex={1} value={texts[n] ?? ''} onChange={(e) => setTexts({ ...texts, [n]: e.target.value })} />
                                        <Text minW="60px" fontSize="xs" color="var(--color-text-muted)" textAlign="right">
                                            {values[n].length > 1 ? `${values[n].length} values` : ''}
                                        </Text>
                                    </HStack>
                                ))}
                            </VStack>

                            <Box borderTop="1px solid" borderColor="var(--color-border)" pt={3}>
                                <Text fontSize="sm" color="var(--color-text)">
                                    {jobs.length} job{jobs.length === 1 ? '' : 's'} in parallel
                                    {jobs.length > MANY_JOBS && <Text as="span" color="orange.500"> (that is a lot)</Text>}
                                </Text>
                                <VStack align="stretch" gap={0} mt={1} maxH="140px" overflowY="auto">
                                    {jobs.slice(0, 50).map((env, i) => (
                                        <Text key={i} fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">
                                            {swept.map(n => `${n}=${env[n]}`).join('  ')}
                                        </Text>
                                    ))}
                                    {jobs.length > 50 && <Text fontSize="xs" color="var(--color-text-muted)">... {jobs.length - 50} more</Text>}
                                </VStack>
                                <Text fontSize="xs" color="var(--color-text-muted)" mt={2}>
                                    Saves the script as <code>{name}.sh</code>, the Slurm settings of the form as the profile{' '}
                                    <code>{cluster}/{name}</code> and the pipeline <code>{name}</code> (all three replaced if they exist).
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
