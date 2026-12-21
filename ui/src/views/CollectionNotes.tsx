import React from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Box, Button, HStack, Spacer, Text, Textarea } from '@chakra-ui/react';
import { LuChevronDown, LuChevronRight, LuFileText, LuPencil } from 'react-icons/lu';
import { getCollectionNotes, saveCollectionNotes } from '../api';
import type { ApiError, CollectionNotes as Notes, CollectionScope } from '../types';
import { Markdown } from '../components/Markdown';
import { toaster } from '../toast';

/**
 * The Markdown note of a collection, above its Overview panels.
 *
 * The panels say what the numbers are; they cannot say what the investigation was for, which arm
 * is the control, or what was already ruled out. That is what goes here, and it is kept as a .md
 * file on disk -- a project's in its own repository, next to the code it describes.
 *
 * It starts collapsed when long, so a note never pushes the charts off the screen; an empty one
 * is a single quiet "add a note" line rather than an empty box.
 */
export const CollectionNotes: React.FC<{ organizer: CollectionScope; value: string }> = ({ organizer, value }) => {
    const queryClient = useQueryClient();
    const key = ['collection-notes', organizer, value];
    const query = useQuery<Notes, ApiError>({
        queryKey: key,
        queryFn: () => getCollectionNotes(organizer, value),
    });

    const [editing, setEditing] = React.useState(false);
    const [draft, setDraft] = React.useState('');
    const [open, setOpen] = React.useState(true);

    const text = query.data?.markdown ?? '';
    const long = text.split('\n').length > 12;

    const mutation = useMutation<unknown, ApiError, string | null>({
        mutationFn: (markdown) => saveCollectionNotes(organizer, value, markdown),
        onSuccess: (_result, markdown) => {
            setEditing(false);
            queryClient.invalidateQueries({ queryKey: key });
            toaster.create({
                title: markdown ? 'Note saved' : 'Note removed',
                description: `${organizer}/${value}`,
                type: 'success',
                duration: 3000,
            });
        },
        onError: (error) => {
            toaster.create({
                title: 'Could not save the note',
                description: error.message,
                type: 'error',
                duration: 5000,
            });
        },
    });

    const startEditing = () => {
        setDraft(text);
        setEditing(true);
        setOpen(true);
    };

    if (query.isLoading) return null;

    if (editing) {
        return (
            <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" p={3} bg="var(--color-bg-card)">
                <HStack mb={2}>
                    <LuFileText />
                    <Text fontSize="sm" fontWeight="bold" color="var(--color-text)">Note</Text>
                    <Text fontSize="xs" color="var(--color-text-muted)">Markdown. Saving an empty note removes it.</Text>
                    <Spacer />
                    <Button size="xs" variant="outline" onClick={() => setEditing(false)} disabled={mutation.isPending}>
                        Cancel
                    </Button>
                    <Button
                        size="xs"
                        bg="var(--color-primary)"
                        color="var(--color-primary-text)"
                        loading={mutation.isPending}
                        onClick={() => mutation.mutate(draft.trim() ? draft : null)}
                    >
                        Save
                    </Button>
                </HStack>
                <Textarea
                    size="sm"
                    fontFamily="mono"
                    rows={Math.min(30, Math.max(8, draft.split('\n').length + 2))}
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    placeholder={'# What this is\n\nWhy these jobs were run, which arm is the control, what to conclude.'}
                    autoFocus
                />
            </Box>
        );
    }

    if (!text) {
        return (
            <HStack>
                <Button size="xs" variant="ghost" color="var(--color-text-muted)" onClick={startEditing}>
                    <LuFileText /> Add a note
                </Button>
            </HStack>
        );
    }

    return (
        <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" bg="var(--color-bg-card)">
            <HStack px={3} py={2} gap={2}>
                <Button
                    size="xs"
                    variant="ghost"
                    px={1}
                    onClick={() => setOpen(!open)}
                    aria-expanded={open}
                    aria-label={open ? 'Collapse the note' : 'Expand the note'}
                >
                    {open ? <LuChevronDown /> : <LuChevronRight />}
                </Button>
                <LuFileText />
                <Text fontSize="sm" fontWeight="bold" color="var(--color-text)">Note</Text>
                {!open && (
                    <Text fontSize="xs" color="var(--color-text-muted)" lineClamp={1}>
                        {text.replace(/[#*`>_-]/g, ' ').trim().slice(0, 120)}
                    </Text>
                )}
                <Spacer />
                {query.data?.path && (
                    <Text fontSize="xs" color="var(--color-text-muted)" title={query.data.path} lineClamp={1} maxW="40ch">
                        {query.data.path}
                    </Text>
                )}
                <Button size="xs" variant="outline" onClick={startEditing}>
                    <LuPencil /> Edit
                </Button>
            </HStack>
            {open && (
                <Box px={4} pb={3} maxH={long ? '40vh' : undefined} overflowY={long ? 'auto' : undefined}>
                    <Markdown>{text}</Markdown>
                </Box>
            )}
        </Box>
    );
};
