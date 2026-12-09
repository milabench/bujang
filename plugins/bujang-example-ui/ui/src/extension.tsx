// An example bujang UI extension: one of each extension point.
import React, { useState } from 'react';
import { Box, Button, Card, Heading, Text, Textarea, VStack } from '@chakra-ui/react';
import { LuFlaskConical } from 'react-icons/lu';
import { useQuery } from '@tanstack/react-query';
import { defineBujangExtension, getJobData } from '@milabench/bujang';
import type { BujangBlockProps, BujangCardProps, BujangJobTabProps, ExtensionBlock } from '@milabench/bujang';

// Overview block `note`: a text kept in the layout (declared by the Python plugin: overview_blocks)
type NoteBlock = ExtensionBlock & { kind: 'note'; text?: string };

const Note: React.FC<BujangBlockProps<NoteBlock>> = ({ block }) => (
    <Text fontSize="sm" whiteSpace="pre-wrap" color="var(--color-text)">{block.text || 'Empty note: edit it with the gear.'}</Text>
);

const NoteEditor: React.FC<BujangBlockProps<NoteBlock> & { onClose: () => void }> = ({ block, onChange, onClose }) => {
    const [text, setText] = useState(block.text ?? '');
    return (
        <VStack align="stretch" gap={2}>
            <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={4} fontSize="sm" />
            <Button size="xs" alignSelf="flex-end" onClick={() => { onChange({ ...block, text }); onClose(); }}>Done</Button>
        </VStack>
    );
};

// a job tab: the data files of the job, from the bujang API
const DataFilesTab: React.FC<BujangJobTabProps> = ({ jobId }) => {
    const { data, error } = useQuery({ queryKey: ['example-ui-data', jobId], queryFn: () => getJobData(jobId) });
    if (error) return <Text color="var(--color-status-failed)">{String((error as { message?: string }).message)}</Text>;
    return (
        <VStack align="stretch" gap={1} p={2}>
            {(data?.files ?? []).map((f) => (
                <Text key={f.path} fontFamily="mono" fontSize="sm">{f.path}</Text>
            ))}
            {data && !data.files.length && <Text color="var(--color-text-muted)">No data file.</Text>}
        </VStack>
    );
};

// a card on the submit page
const ClusterHint: React.FC<BujangCardProps> = ({ cluster }) => (
    <Card.Root bg="var(--color-bg-card)" borderWidth="1px" borderColor="var(--color-border)" p={4}>
        <Text fontSize="sm" color="var(--color-text-muted)">Example card: submitting to <b>{cluster || '…'}</b>.</Text>
    </Card.Root>
);

// a page with its side panel entry
const LabPage: React.FC = () => (
    <Box p={6}>
        <Heading size="lg" mb={2}>Lab</Heading>
        <Text color="var(--color-text-muted)">A page added by the example-ui extension.</Text>
    </Box>
);

export default defineBujangExtension({
    name: 'example-ui',
    blocks: [{ kind: 'note', label: 'Note', render: Note, editor: NoteEditor, create: () => ({ kind: 'note', title: 'Note', text: '' }) }],
    pages: [{ id: 'lab', path: '/lab', element: <LabPage />, nav: { label: 'Lab', icon: LuFlaskConical } }],
    jobTabs: [{ id: 'files', label: 'Data files', render: DataFilesTab }],
    cards: [{ id: 'cluster-hint', slot: 'submit.left', render: ClusterHint }],
    theme: {
        brand: { name: 'bujang · example' },
        colors: { light: { '--color-primary': '#7c3aed', '--color-primary-hover': '#6d28d9' }, dark: { '--color-primary': '#a78bfa' } },
    },
});
