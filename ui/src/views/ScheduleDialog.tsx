/**
 * Schedule: the job of the submit page as a scheduled job (a name and a cron expression). The
 * submit page builds the request (script, Slurm settings) and closes the dialog once it is saved.
 */
import React, { useState } from 'react';
import { Button, Dialog, HStack, Input, NativeSelect, Text, VStack } from '@chakra-ui/react';

const CRON_PRESETS: { label: string; cron: string }[] = [
    { label: 'Daily at midnight',       cron: '0 0 * * *' },
    { label: 'Weekly on Sunday at 2am', cron: '0 2 * * 0' },
    { label: 'Monthly on the 1st',      cron: '0 0 1 * *' },
    { label: 'Weekdays at midnight',    cron: '0 0 * * 1-5' },
    { label: 'Custom',                  cron: '' },
];

interface ScheduleDialogProps {
    onClose: () => void;
    onSave: (name: string, cron: string) => void;
    isSaving: boolean;
    /** default name: the template or job name */
    baseName: string;
    /** the dialog's note on what is saved (default: the submit page's script and settings) */
    note?: string;
    title?: string;
}

const ScheduleDialog: React.FC<ScheduleDialogProps> = ({ onClose, onSave, isSaving, baseName, note, title }) => {
    const [name, setName] = useState(baseName.replace(/\.sh$/, ''));
    const [preset, setPreset] = useState(CRON_PRESETS[0].cron);
    const [custom, setCustom] = useState(CRON_PRESETS[0].cron);
    const cron = (preset === '' ? custom : preset).trim();
    const issue = !name.trim() ? 'give the schedule a name' : !cron ? 'give a cron expression' : null;

    return (
        <Dialog.Root open onOpenChange={(details) => { if (!details.open) onClose(); }} size="md">
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content className="bujang-dialog">
                    <Dialog.Header py={3} px={4} borderBottom="1px solid" borderColor="var(--color-border)">
                        <Dialog.Title fontSize="md" color="var(--color-text)">{title ?? 'Schedule this job'}</Dialog.Title>
                    </Dialog.Header>
                    <Dialog.Body px={4} py={4}>
                        <VStack align="stretch" gap={3}>
                            <HStack gap={3}>
                                <Text minW="90px" fontSize="sm" color="var(--color-text)">Name</Text>
                                <Input size="sm" value={name} onChange={(e) => setName(e.target.value)} placeholder="Schedule name" />
                            </HStack>
                            <HStack gap={3}>
                                <Text minW="90px" fontSize="sm" color="var(--color-text)">When</Text>
                                <NativeSelect.Root size="sm">
                                    <NativeSelect.Field
                                        value={preset}
                                        onChange={(e) => {
                                            setPreset(e.target.value);
                                            if (e.target.value !== '') setCustom(e.target.value);
                                        }}
                                    >
                                        {CRON_PRESETS.map(p => (
                                            <option key={p.cron || '__custom'} value={p.cron}>{p.label}</option>
                                        ))}
                                    </NativeSelect.Field>
                                    <NativeSelect.Indicator />
                                </NativeSelect.Root>
                            </HStack>
                            <HStack gap={3}>
                                <Text minW="90px" fontSize="sm" color="var(--color-text)">Cron</Text>
                                <Input
                                    size="sm"
                                    fontFamily="mono"
                                    placeholder="* * * * *"
                                    value={preset === '' ? custom : preset}
                                    onChange={(e) => { setCustom(e.target.value); setPreset(''); }}
                                />
                            </HStack>
                            <Text fontSize="xs" color="var(--color-text-muted)">
                                {note ?? 'Saves the script and the Slurm settings of the form as they are now.'}
                            </Text>
                        </VStack>
                    </Dialog.Body>
                    <Dialog.Footer py={3} px={4} borderTop="1px solid" borderColor="var(--color-border)">
                        {issue && <Text fontSize="sm" color="var(--color-text-muted)" mr="auto">{issue}</Text>}
                        <Button variant="ghost" size="sm" onClick={onClose} color="var(--color-text)">Cancel</Button>
                        <Button
                            size="sm"
                            onClick={() => onSave(name.trim(), cron)}
                            disabled={!!issue}
                            loading={isSaving}
                            bg="var(--color-primary)"
                            color="var(--color-primary-text)"
                            _hover={{ bg: 'var(--color-primary-hover)' }}
                        >
                            Schedule
                        </Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};

export default ScheduleDialog;
