import React, { useEffect, useState } from 'react';
import { Badge, Box, Button, Dialog, Field, HStack, Input, Text, VStack, Wrap } from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuFolderPlus, LuGitCommitHorizontal, LuStar } from 'react-icons/lu';
import { getJobMarks, saveSlurmJob, setJobMarks } from '../api';
import { groupColorPalette } from '../jobStatus';
import type { ApiError, JobMarks } from '../types';
import { toaster } from '../toast';

const marksKey = (jrJobId: string) => ['bujang-job-marks', jrJobId];

/** Same rule as the server (safe_segment): one folder name */
const groupName = (value: string) => value.trim().replace(/[^A-Za-z0-9._@+=,-]/g, '_').replace(/^[._]+|[._]+$/g, '');

/** The marks of a job, and their update (the job lists and the organizer filters follow) */
const useJobMarks = (jrJobId: string) => {
    const queryClient = useQueryClient();
    const query = useQuery<JobMarks, ApiError>({
        queryKey: marksKey(jrJobId),
        queryFn: () => getJobMarks(jrJobId),
        enabled: !!jrJobId,
        retry: false,
    });
    const mutation = useMutation<JobMarks, ApiError, { important?: boolean; groups?: string[] }>({
        mutationFn: (marks) => setJobMarks(jrJobId, marks),
        onSuccess: (marks) => {
            queryClient.setQueryData(marksKey(jrJobId), marks);
            queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
            queryClient.invalidateQueries({ queryKey: ['bujang-organizers'] });
        },
        onError: (error) => {
            toaster.create({ title: 'Could not update the job', description: error.message, type: 'error', duration: 5000 });
        },
    });
    return { marks: query.data, isLoading: query.isLoading, update: mutation.mutate, isUpdating: mutation.isPending };
};

/** Star toggle: mark the job important (kept in its meta folder, shown on the jobs page) */
export const JobImportantButton: React.FC<{ jrJobId: string }> = ({ jrJobId }) => {
    const { marks, update, isUpdating } = useJobMarks(jrJobId);
    const important = !!marks?.important;
    return (
        <Button
            variant={important ? 'solid' : 'outline'}
            colorPalette="yellow"
            onClick={() => update({ important: !important })}
            loading={isUpdating}
            disabled={!marks}
            title={important ? 'Important: click to unmark' : 'Mark this job important'}
        >
            <LuStar fill={important ? 'currentColor' : 'none'} />
            {important ? 'Important' : 'Mark Important'}
        </Button>
    );
};

/**
 * "Groups" button and its dialog: mark the job important (the built-in group, first in the list), add it
 * to existing groups or a new one (groups/<group>/<job id>), and commit the job folder when the local
 * cache is a git repository. The button shows a filled star when the job is important.
 */
export const JobGroupsButton: React.FC<{ jrJobId: string }> = ({ jrJobId }) => {
    const { marks, update, isUpdating } = useJobMarks(jrJobId);
    const [open, setOpen] = useState(false);
    const [selected, setSelected] = useState<string[]>([]);
    const [important, setImportant] = useState(false);
    const [newGroup, setNewGroup] = useState('');
    const [message, setMessage] = useState('');
    const [committing, setCommitting] = useState(false);

    useEffect(() => {
        if (open && marks) {
            setSelected(marks.groups);
            setImportant(!!marks.important);
            setNewGroup('');
            setMessage('');
        }
    }, [open, marks]);

    const known = Object.keys(marks?.all_groups || {});
    const choices = [...new Set([...known, ...selected])].sort();
    const toggle = (name: string) =>
        setSelected((current) => (current.includes(name) ? current.filter((g) => g !== name) : [...current, name]));
    const addNew = () => {
        const name = groupName(newGroup);
        if (!name) return;
        if (!selected.includes(name)) setSelected([...selected, name]);
        setNewGroup('');
    };

    const save = () => {
        // a name typed but not added yet counts too
        const pending = groupName(newGroup);
        const groups = pending && !selected.includes(pending) ? [...selected, pending] : selected;
        update({ important, groups }, { onSuccess: () => setOpen(false) });
    };

    const commit = async () => {
        if (!message.trim()) return;
        setCommitting(true);
        try {
            const result = await saveSlurmJob(jrJobId, message.trim());
            if (result.error) throw new Error(result.error);
            toaster.create({ title: 'Job committed', description: `${jrJobId}: "${message.trim()}"`, type: 'success', duration: 5000 });
            setMessage('');
        } catch (error) {
            toaster.create({ title: 'Commit failed', description: (error as Error).message, type: 'error', duration: 5000 });
        } finally {
            setCommitting(false);
        }
    };

    const isImportant = !!marks?.important;
    const count = (marks?.groups.length || 0) + (isImportant ? 1 : 0);
    return (
        <>
            <Button
                variant="outline"
                colorPalette="purple"
                onClick={() => setOpen(true)}
                disabled={!marks}
                title={isImportant ? 'Important, and in its groups: click to change' : 'Mark the job important, add it to groups'}
            >
                {isImportant ? (
                    <Box as="span" display="inline-flex" color="yellow.500">
                        <LuStar fill="currentColor" />
                    </Box>
                ) : (
                    <LuFolderPlus />
                )}
                Groups{count ? ` (${count})` : ''}
            </Button>
            <Dialog.Root open={open} onOpenChange={(details) => setOpen(details.open)}>
                <Dialog.Backdrop />
                <Dialog.Positioner>
                    <Dialog.Content className="bujang-dialog">
                        <Dialog.Header>
                            <Dialog.Title>Groups of this job</Dialog.Title>
                            <Dialog.CloseTrigger />
                        </Dialog.Header>
                        <Dialog.Body>
                            <VStack align="stretch" gap={4}>
                                <Text fontSize="sm" color="var(--color-text-muted)">
                                    A job can be in several groups. Important is the built-in one (the star of
                                    the jobs page). The jobs page filters by group, and the local cache links the
                                    job under <code>groups/&lt;group&gt;/</code>.
                                </Text>
                                <Wrap gap={2}>
                                    <Button
                                        size="sm"
                                        variant={important ? 'solid' : 'outline'}
                                        colorPalette="yellow"
                                        onClick={() => setImportant(!important)}
                                        aria-pressed={important}
                                    >
                                        <LuStar fill={important ? 'currentColor' : 'none'} />
                                        Important
                                    </Button>
                                    {choices.map((name) => {
                                        const on = selected.includes(name);
                                        return (
                                            <Button
                                                key={name}
                                                size="sm"
                                                variant={on ? 'solid' : 'outline'}
                                                colorPalette={groupColorPalette(name)}
                                                onClick={() => toggle(name)}
                                            >
                                                {name}
                                                {!!marks?.all_groups[name] && (
                                                    <Badge size="xs" variant="subtle" title="jobs in this group">{marks.all_groups[name]}</Badge>
                                                )}
                                            </Button>
                                        );
                                    })}
                                    {choices.length === 0 && (
                                        <Text fontSize="sm" alignSelf="center" color="var(--color-text-muted)">
                                            no other group yet: create one below
                                        </Text>
                                    )}
                                </Wrap>
                                <Field.Root>
                                    <Field.Label>New group</Field.Label>
                                    <HStack w="100%">
                                        <Input
                                            value={newGroup}
                                            onChange={(e) => setNewGroup(e.target.value)}
                                            placeholder="baselines, b200-tuning, ..."
                                            onKeyDown={(e) => { if (e.key === 'Enter') addNew(); }}
                                        />
                                        <Button variant="outline" onClick={addNew} disabled={!groupName(newGroup)}>Add</Button>
                                    </HStack>
                                    {newGroup && groupName(newGroup) !== newGroup.trim() && (
                                        <Field.HelperText>Saved as <code>{groupName(newGroup)}</code></Field.HelperText>
                                    )}
                                </Field.Root>

                                {marks?.git && (
                                    <Box borderTop="1px solid" borderColor="var(--color-border)" pt={4}>
                                        <Field.Root>
                                            <Field.Label>Commit the job folder (git)</Field.Label>
                                            <HStack w="100%">
                                                <Input
                                                    value={message}
                                                    onChange={(e) => setMessage(e.target.value)}
                                                    placeholder="Commit message"
                                                    onKeyDown={(e) => { if (e.key === 'Enter') commit(); }}
                                                />
                                                <Button variant="outline" onClick={commit} loading={committing} disabled={!message.trim()}>
                                                    <LuGitCommitHorizontal /> Commit
                                                </Button>
                                            </HStack>
                                        </Field.Root>
                                    </Box>
                                )}
                            </VStack>
                        </Dialog.Body>
                        <Dialog.Footer>
                            <Button variant="outline" mr={3} onClick={() => setOpen(false)}>Cancel</Button>
                            <Button colorPalette="purple" onClick={save} loading={isUpdating}>Save groups</Button>
                        </Dialog.Footer>
                    </Dialog.Content>
                </Dialog.Positioner>
            </Dialog.Root>
        </>
    );
};

/** Star of a job in a list: click to toggle */
export const JobImportantStar: React.FC<{ jrJobId: string; important: boolean }> = ({ jrJobId, important }) => {
    const queryClient = useQueryClient();
    const [busy, setBusy] = useState(false);
    const toggle = async (e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setBusy(true);
        try {
            const marks = await setJobMarks(jrJobId, { important: !important });
            queryClient.setQueryData(marksKey(jrJobId), marks);
            await queryClient.invalidateQueries({ queryKey: ['slurm-persisted-jobs'] });
        } catch (error) {
            toaster.create({ title: 'Could not update the job', description: (error as Error).message, type: 'error', duration: 5000 });
        } finally {
            setBusy(false);
        }
    };
    return (
        <Box
            as="button"
            onClick={toggle}
            opacity={busy ? 0.5 : important ? 1 : 0.35}
            _hover={{ opacity: 1 }}
            color={important ? 'yellow.500' : 'var(--color-text-muted)'}
            title={important ? 'Important: click to unmark' : 'Mark important'}
            aria-label={important ? 'Unmark important' : 'Mark important'}
            display="inline-flex"
            verticalAlign="middle"
        >
            <LuStar fill={important ? 'currentColor' : 'none'} />
        </Box>
    );
};
