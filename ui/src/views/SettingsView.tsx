import React, { useEffect, useMemo, useState } from 'react';
import {
    Box,
    VStack,
    HStack,
    Heading,
    Text,
    Button,
    Badge,
    Table,
    Spinner,
    Grid,
    Code,
    Input,
    Field,
    NativeSelect,
    Checkbox,
    Alert,
    Textarea,
} from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import {
    LuBot,
    LuDatabase,
    LuFolder,
    LuInfo,
    LuKeyRound,
    LuLock,
    LuPlugZap,
    LuRefreshCw,
    LuSettings,
    LuTerminal,
    LuTrash2,
    LuTable,
} from 'react-icons/lu';
import {
    deleteSlurmSecret,
    getSettings,
    getSettingsSecrets,
    getUpdateCheck,
    getSshSettings,
    installSshConfig,
    planSshConfig,
    removeSshConfig,
    setSlurmSecret,
    testSshConnections,
    updateSettings,
} from '../api';
import type {
    ApiError,
    SettingsDatabaseTable,
    SettingsField,
    SettingsInfo,
    SettingsOrigin,
    SettingsSecrets,
    SshCheckResult,
    SshPlan,
    SshHostMerge, SshPluginStatus,
    SshSettings,
    SshTestResponse,
    UpdateCheck,
} from '../types';
import { toaster } from '../toast';
import { Tooltip } from '../components/tooltip';
import { LinkableCard, Steps, useHashScroll } from '../components/LinkableCard';
import { useBujangPaths } from '../context';
import { usePageTitle } from '../hooks/usePageTitle';
import { useSshConnectGate } from '../components/SshConnectDialog';

export const SETTINGS_KEY = ['bujang-settings'];

const inputStyle = {
    bg: 'var(--color-input-bg)',
    borderColor: 'var(--color-input-border)',
    color: 'var(--color-text)',
} as const;

const errorMessage = (error: unknown) => (error as ApiError)?.message || String(error);

const fail = (title: string) => (error: unknown) =>
    toaster.create({ title, description: errorMessage(error), type: 'error', closable: true });

// ─── Layout pieces ──────────────────────────────────────────────────

/** A card of the page, linkable: /settings#<id> (SECTIONS) */
const Section = LinkableCard;

/** The cards of the page, in order: their ids are the URL hashes (/settings#ssh) */
const SECTIONS: { id: string; label: string }[] = [
    { id: 'general', label: 'General' },
    { id: 'display', label: 'Display' },
    { id: 'ssh', label: 'SSH' },
    { id: 'secrets', label: 'Secrets' },
    { id: 'folders', label: 'Folders' },
    { id: 'database', label: 'Database' },
    { id: 'mcp', label: 'Agents (MCP)' },
];

const formatBytes = (n: number | null | undefined) => {
    if (n == null) return '—';
    if (n < 1024) return `${n} B`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let v = n / 1024;
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
};

/** Tables of a database and their rows */
const TablesTable: React.FC<{ tables: SettingsDatabaseTable[] }> = ({ tables }) => (
    <Table.Root size="sm" variant="outline">
        <Table.Header>
            <Table.Row>
                <Table.ColumnHeader>Table</Table.ColumnHeader>
                <Table.ColumnHeader>Holds</Table.ColumnHeader>
                <Table.ColumnHeader textAlign="end">Rows</Table.ColumnHeader>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {tables.map(t => (
                <Table.Row key={t.name}>
                    <Table.Cell fontFamily="mono" fontSize="xs">{t.name}</Table.Cell>
                    <Table.Cell fontSize="xs" color="var(--color-text-muted)">{t.description || '—'}</Table.Cell>
                    <Table.Cell textAlign="end">{t.exists ? t.rows ?? '?' : <Badge size="sm">not created</Badge>}</Table.Cell>
                </Table.Row>
            ))}
        </Table.Body>
    </Table.Root>
);

/** Label / value rows */
const KV: React.FC<{ rows: [string, React.ReactNode][] }> = ({ rows }) => (
    <Grid templateColumns={{ base: '1fr', md: '200px 1fr' }} columnGap={4} rowGap={2}>
        {rows.map(([label, value]) => (
            <React.Fragment key={label}>
                <Text fontSize="sm" fontWeight="semibold" color="var(--color-text-muted)">{label}</Text>
                <Box fontSize="sm" color="var(--color-text)" minW={0} wordBreak="break-all">{value}</Box>
            </React.Fragment>
        ))}
    </Grid>
);

const Mono: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Code fontSize="xs" bg="var(--color-bg-stripe)" color="var(--color-text)" wordBreak="break-all">{children}</Code>
);

const SubHeading: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <Text fontSize="sm" fontWeight="semibold" color="var(--color-text)">{children}</Text>
);

function originLabel(origin: SettingsOrigin): string {
    switch (origin.kind) {
        case 'env': return `env ${origin.name}`;
        case 'default': return 'default';
        case 'code': return 'set in code';
        case 'workdir': return 'workdir';
        case 'plugin': return `plugin ${origin.name}`;
        case 'explicit': return 'host config';
        case 'defaults': return 'built-in';
        default: return `${origin.kind} ${origin.name}`;
    }
}

const OriginBadge: React.FC<{ origin: SettingsOrigin }> = ({ origin }) => {
    const palette = origin.kind === 'env' ? 'orange' : origin.kind === 'plugin' ? 'purple' : origin.kind === 'user' ? 'blue' : 'gray';
    const badge = <Badge size="sm" colorPalette={palette} variant="subtle">{originLabel(origin)}</Badge>;
    return origin.path ? <Tooltip content={origin.path} showArrow>{badge}</Tooltip> : badge;
};

/** Badges of an editable field: origin, env override, restart needed */
const FieldBadges: React.FC<{ field: SettingsField<unknown>; fileLabel?: string }> = ({ field }) => (
    <HStack gap={1} wrap="wrap">
        <OriginBadge origin={field.origin} />
        {field.env && (
            <Tooltip content={`${field.env} is set: it wins over the user file`} showArrow>
                <Badge size="sm" colorPalette="orange">{field.env} overrides the file</Badge>
            </Tooltip>
        )}
        {field.restart && <Badge size="sm" variant="outline">applies at startup</Badge>}
        {field.pending && <Badge size="sm" colorPalette="yellow">restart needed</Badge>}
    </HStack>
);

const ReadOnlyNote: React.FC<{ reason: string | null }> = ({ reason }) => (
    <Alert.Root status="info" variant="subtle" borderRadius="md">
        <Alert.Indicator><LuLock /></Alert.Indicator>
        <Alert.Content>
            <Alert.Title>Read-only</Alert.Title>
            <Alert.Description fontSize="sm">
                {reason || 'This server does not allow editing the settings.'} The values below are what the server
                uses; change them with <Code fontSize="xs">bujang init</Code>, <Code fontSize="xs">bujang ssh</Code> or
                in the host's configuration.
            </Alert.Description>
        </Alert.Content>
    </Alert.Root>
);

// ─── General ────────────────────────────────────────────────────────

/**
 * The version, and a button asking PyPI now (the server asks once a day). The answer is the one the
 * side panel reads: when a newer bujang is out, its Update button shows at once.
 */
const VersionCheck: React.FC<{ version: string }> = ({ version }) => {
    const queryClient = useQueryClient();
    const check = useMutation<UpdateCheck, ApiError>({
        mutationFn: () => getUpdateCheck(true),
        onSuccess: (data) => queryClient.setQueryData(['bujang-update'], data),
        onError: fail('Could not check for updates'),
    });
    const data = check.data;
    let result: React.ReactNode = null;
    if (data && !data.enabled) {
        result = <Text fontSize="sm" color="var(--color-text-muted)">the check is off (BUJANG_UPDATE_CHECK=0)</Text>;
    } else if (data?.error) {
        result = <Text fontSize="sm" color="var(--color-status-failed)">cannot reach PyPI: {data.error}</Text>;
    } else if (data?.update_available && data.latest) {
        const command = data.install.command?.join(' ');
        result = (
            <Text fontSize="sm" color="var(--color-text)">
                <Badge colorPalette="blue" mr={2}>v{data.latest} available</Badge>
                {data.can_update
                    ? 'update with the button of the side panel'
                    : <>{data.reason ?? ''}{command && <> run <Mono>{command}</Mono></>}</>}
            </Text>
        );
    } else if (data) {
        result = <Badge colorPalette="green">up to date</Badge>;
    }
    return (
        <HStack gap={3} wrap="wrap">
            <Mono>{version}</Mono>
            <Button size="xs" variant="outline" onClick={() => check.mutate()} loading={check.isPending} loadingText="Checking">
                <LuRefreshCw /> Check for updates
            </Button>
            {result}
        </HStack>
    );
};

const GeneralCard: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const g = info.general;
    const mcp = g.mcp;
    let mcpText: React.ReactNode;
    if (mcp.mounted) mcpText = <Mono>{`${window.location.origin}${mcp.path || '/mcp'}`}</Mono>;
    else if (mcp.url) mcpText = <Mono>{mcp.url}</Mono>;
    else if (mcp.disabled) mcpText = <Text>off (<Mono>--no-mcp</Mono>)</Text>;
    else mcpText = <Text color="var(--color-text-muted)">not served by this app</Text>;
    return (
        <Section id="general" icon={<LuInfo />} title="General">
            <KV
                rows={[
                    ['bujang version', <VersionCheck key="v" version={g.version} />],
                    [
                        'Plugins',
                        g.plugins.length ? (
                            <HStack gap={1} wrap="wrap">
                                {g.plugins.map(p => (
                                    <Badge key={p.name} colorPalette="purple" variant="subtle">
                                        {p.name}{p.version ? ` ${p.version}` : ''}{p.ssh_config ? ' · ssh config' : ''}
                                    </Badge>
                                ))}
                            </HStack>
                        ) : <Text color="var(--color-text-muted)">none</Text>,
                    ],
                    ['Default cluster', g.default_cluster ? <Mono>{g.default_cluster}</Mono> : '—'],
                    ['Clusters', g.clusters.length ? g.clusters.join(', ') : '—'],
                    ['MCP endpoint', mcpText],
                    [
                        'Server',
                        g.server.standalone
                            ? <Text>bujang serve, listening on <Mono>{g.server.host || '?'}</Mono></Text>
                            : <Text color="var(--color-text-muted)">embedded in the host app</Text>,
                    ],
                ]}
            />
        </Section>
    );
};

// ─── Display ────────────────────────────────────────────────────────

/** jobs_merged: one table for the active and the persisted jobs on the Jobs page; saved at once */
export const DisplayCard: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const queryClient = useQueryClient();
    const field = info.fields.jobs_merged;
    const editable = info.writable && !!info.user_file.path && !field.overridden;
    const save = useMutation({
        mutationFn: (value: boolean) => updateSettings({ jobs_merged: value }),
        onSuccess: (out) => queryClient.setQueryData(SETTINGS_KEY, out.settings),
        onError: fail('Could not save jobs_merged'),
    });
    return (
        <Section id="display" icon={<LuTable />} title="Display" subtitle="Saved to the user file, applies now.">
            <Field.Root>
                <HStack justify="space-between" w="100%" wrap="wrap" gap={2}>
                    <Checkbox.Root
                        checked={field.value !== false}
                        disabled={!editable || save.isPending}
                        onCheckedChange={(e) => save.mutate(!!e.checked)}
                    >
                        <Checkbox.HiddenInput />
                        <Checkbox.Control />
                        <Checkbox.Label color="var(--color-text)" fontSize="sm">
                            One table for the active and the persisted jobs (jobs_merged)
                        </Checkbox.Label>
                    </Checkbox.Root>
                    <FieldBadges field={field} />
                </HStack>
                <Field.HelperText color="var(--color-text-muted)">
                    Jobs page. Unchecked: a table for the active jobs and one for the persisted jobs.
                </Field.HelperText>
            </Field.Root>
        </Section>
    );
};

// ─── Folders ────────────────────────────────────────────────────────

/** show_examples: list the example scripts and pipelines (built-in, *_example*); saved at once */
const ExamplesToggle: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const queryClient = useQueryClient();
    const field = info.fields.show_examples;
    const editable = info.writable && !!info.user_file.path && !field.overridden;
    const save = useMutation({
        mutationFn: (value: boolean) => updateSettings({ show_examples: value }),
        onSuccess: (out) => {
            queryClient.setQueryData(SETTINGS_KEY, out.settings);
            // the dropdowns of the submit, scheduled jobs and pipelines pages
            queryClient.invalidateQueries({ queryKey: ['slurm-templates'] });
            queryClient.invalidateQueries({ queryKey: ['pipeline-template-files'] });
        },
        onError: fail('Could not save show_examples'),
    });
    return (
        <Field.Root>
            <HStack justify="space-between" w="100%" wrap="wrap" gap={2}>
                <Checkbox.Root
                    checked={field.value !== false}
                    disabled={!editable || save.isPending}
                    onCheckedChange={(e) => save.mutate(!!e.checked)}
                >
                    <Checkbox.HiddenInput />
                    <Checkbox.Control />
                    <Checkbox.Label color="var(--color-text)" fontSize="sm">
                        List the example scripts and pipelines (show_examples)
                    </Checkbox.Label>
                </Checkbox.Root>
                <FieldBadges field={field} />
            </HStack>
            <Field.HelperText color="var(--color-text-muted)">
                The built-in examples and the files named <Mono>*_example*</Mono> (plugins). Unchecked, they are left out
                of the script and pipeline lists but still found by name. Your saved scripts are always listed.
            </Field.HelperText>
        </Field.Root>
    );
};

export const FoldersCard: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const queryClient = useQueryClient();
    const { local_cache, workdir } = info.fields;
    const initial = useMemo(
        () => ({ local_cache: local_cache.file ?? local_cache.value ?? '', workdir: workdir.file ?? workdir.value ?? '' }),
        [local_cache, workdir],
    );
    const [values, setValues] = useState(initial);
    useEffect(() => setValues(initial), [initial]);

    const save = useMutation({
        mutationFn: () => {
            const changed: Record<string, string> = {};
            if (values.local_cache !== initial.local_cache) changed.local_cache = values.local_cache;
            if (values.workdir !== initial.workdir) changed.workdir = values.workdir;
            return updateSettings(changed);
        },
        onSuccess: (out) => {
            queryClient.setQueryData(SETTINGS_KEY, out.settings);
            const notes = [
                out.applied.length ? `applied now: ${out.applied.join(', ')}` : '',
                out.restart.length ? `restart the server for: ${out.restart.join(', ')}` : '',
            ].filter(Boolean);
            toaster.create({ title: `Saved to ${out.written?.path ?? 'the user file'}`, description: notes.join('; '), type: 'success' });
        },
        onError: fail('Could not save the folders'),
    });

    const editable = info.writable && !!info.user_file.path;
    const dirty = values.local_cache !== initial.local_cache || values.workdir !== initial.workdir;

    const row = (key: 'local_cache' | 'workdir', label: string, help: string) => {
        const field = info.fields[key];
        return (
            <Field.Root>
                <HStack justify="space-between" w="100%" wrap="wrap" gap={2}>
                    <Field.Label mb={0} color="var(--color-text)">{label}</Field.Label>
                    <FieldBadges field={field} />
                </HStack>
                <Input
                    {...inputStyle}
                    size="sm"
                    fontFamily="mono"
                    value={values[key]}
                    disabled={!editable}
                    onChange={(e) => setValues(v => ({ ...v, [key]: e.target.value }))}
                />
                <Field.HelperText color="var(--color-text-muted)">
                    {help}
                    {field.file !== null && field.file !== field.value && (
                        <> Running with <Mono>{field.value}</Mono>.</>
                    )}
                    {field.overridden && field.origin.kind !== 'env' && (
                        <> The user file has no effect: {originLabel(field.origin)} sets it.</>
                    )}
                </Field.HelperText>
            </Field.Root>
        );
    };

    return (
        <Section
            id="folders"
            icon={<LuFolder />}
            title="Folders"
            subtitle={<>Saved to the user file, like <Code fontSize="xs">bujang init</Code>.</>}
        >
            {row('local_cache', 'Job folder (local_cache)', 'Where the jobs are mirrored on this machine (logs, outputs, database, secrets).')}
            {row('workdir', 'Default remote workdir (workdir)', 'Job folders on the clusters that do not set their own remote_folder.')}
            {editable && (
                <HStack>
                    <Button size="sm" colorPalette="blue" disabled={!dirty} loading={save.isPending} onClick={() => save.mutate()}>
                        Save
                    </Button>
                    <Button size="sm" variant="ghost" disabled={!dirty} onClick={() => setValues(initial)}>Reset</Button>
                </HStack>
            )}

            <ExamplesToggle info={info} />

            <KV
                rows={[
                    [
                        'User config file',
                        info.user_file.path
                            ? <HStack gap={2} wrap="wrap"><Mono>{info.user_file.path}</Mono>{!info.user_file.exists && <Badge size="sm">not created yet</Badge>}</HStack>
                            : <Text color="var(--color-text-muted)">turned off (user_config_dir is empty)</Text>,
                    ],
                    ['Secrets file', <Mono key="s">{info.secrets_file}</Mono>],
                ]}
            />
            {info.user_file.error && <Text fontSize="sm" color="var(--color-status-failed)">{info.user_file.error}</Text>}

            <Box>
                <SubHeading>Remote folder of each cluster</SubHeading>
                <Table.Root size="sm" variant="outline" mt={2}>
                    <Table.Header>
                        <Table.Row>
                            <Table.ColumnHeader>Cluster</Table.ColumnHeader>
                            <Table.ColumnHeader>ssh alias</Table.ColumnHeader>
                            <Table.ColumnHeader>remote_folder</Table.ColumnHeader>
                            <Table.ColumnHeader>From</Table.ColumnHeader>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {info.clusters.map(c => (
                            <Table.Row key={c.name}>
                                <Table.Cell fontWeight="semibold">{c.name}</Table.Cell>
                                <Table.Cell fontFamily="mono" fontSize="xs">{c.ssh}</Table.Cell>
                                <Table.Cell fontFamily="mono" fontSize="xs">{c.remote_folder}</Table.Cell>
                                <Table.Cell><OriginBadge origin={c.origin} /></Table.Cell>
                            </Table.Row>
                        ))}
                    </Table.Body>
                </Table.Root>
            </Box>

            <Box>
                <SubHeading>Config sources (merge order, later wins)</SubHeading>
                <VStack align="stretch" gap={1} mt={2}>
                    {info.sources.sources.map((s, i) => (
                        <HStack key={`${s.name}-${i}`} gap={2} fontSize="sm" minW={0}>
                            <Badge size="sm" variant="subtle" colorPalette={s.kind === 'plugin' ? 'purple' : s.kind === 'user' ? 'blue' : 'gray'}>
                                {s.kind}
                            </Badge>
                            <Text color="var(--color-text)" flexShrink={0}>{s.name}</Text>
                            {s.path && <Text fontFamily="mono" fontSize="xs" color="var(--color-text-muted)" truncate>{s.path}</Text>}
                        </HStack>
                    ))}
                </VStack>
            </Box>
        </Section>
    );
};

// ─── Database ───────────────────────────────────────────────────────

const DatabaseCard: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const queryClient = useQueryClient();
    const db = info.database;
    const field = info.fields.database_url;
    const initial = field.file ?? '';
    const [url, setUrl] = useState(initial);
    useEffect(() => setUrl(initial), [initial]);

    const save = useMutation({
        mutationFn: (value: string | null) => updateSettings({ database_url: value }),
        onSuccess: (out) => {
            queryClient.setQueryData(SETTINGS_KEY, out.settings);
            toaster.create({
                title: 'Database URL saved',
                description: out.restart.length ? 'Restart the server to use it.' : 'It is overridden: see the badges.',
                type: 'success',
            });
        },
        onError: fail('Could not save the database URL'),
    });

    const editable = info.writable && db.editable && field.editable;
    const backend = db.backend === 'sqlite'
        ? <Text>sqlite, file <Mono>{db.sqlite_path || ':memory:'}</Mono></Text>
        : db.backend
            ? <Text>{db.backend}{db.host ? <> on <Mono>{db.host}</Mono></> : null}{db.name ? <>, database <Mono>{db.name}</Mono></> : null}</Text>
            : '—';

    return (
        <Section
            id="database"
            icon={<LuDatabase />}
            title="Database"
            subtitle={<>
                The scheduled jobs live in the database below (SQLAlchemy: <Code fontSize="xs">database_url</Code> or
                the host's); everything else bujang keeps in the SQLite files of the job folder. The job folders do not
                depend on either: delete <Code fontSize="xs">state.db</Code> and its index is rebuilt.
            </>}
        >
            <SubHeading>Scheduled jobs database</SubHeading>
            <KV
                rows={[
                    ['URL', db.url ? <Mono>{db.url}</Mono> : <Text color="var(--color-text-muted)">no database (scheduled jobs off)</Text>],
                    ['Backend', backend],
                    [
                        'Provided by',
                        db.host_provided
                            ? <HStack gap={2}><Badge colorPalette="purple">host app</Badge><Text fontSize="sm" color="var(--color-text-muted)">passed in code ({db.kind}), not editable</Text></HStack>
                            : <FieldBadges field={field} />,
                    ],
                ]}
            />
            {db.error && <Text fontSize="sm" color="var(--color-status-failed)">{db.error}</Text>}
            {db.tables.length > 0 && <TablesTable tables={db.tables} />}
            {!db.host_provided && (
                <Field.Root>
                    <Field.Label color="var(--color-text)">database_url in the user file</Field.Label>
                    <HStack w="100%">
                        <Input
                            {...inputStyle}
                            size="sm"
                            fontFamily="mono"
                            placeholder="empty: sqlite in the job folder"
                            value={url}
                            disabled={!editable}
                            onChange={(e) => setUrl(e.target.value)}
                        />
                        {editable && (
                            <>
                                <Button size="sm" colorPalette="blue" disabled={url === initial} loading={save.isPending}
                                        onClick={() => save.mutate(url.trim() ? url : null)}>
                                    Save
                                </Button>
                                {initial && (
                                    <Button size="sm" variant="outline" loading={save.isPending} onClick={() => save.mutate(null)}>
                                        Use the default
                                    </Button>
                                )}
                            </>
                        )}
                    </HStack>
                    <Field.HelperText color="var(--color-text-muted)">
                        Read at startup: restart the server after a change. The password is never shown (***).
                    </Field.HelperText>
                </Field.Root>
            )}
            {(db.local || []).map(local => (
                <Box key={local.name} borderTopWidth="1px" borderColor="var(--color-border)" pt={4}>
                    <HStack gap={2} wrap="wrap" mb={1}>
                        <SubHeading>{local.name}</SubHeading>
                        {local.exists ? <Badge size="sm" variant="subtle">{formatBytes(local.size)}</Badge> : <Badge size="sm">not created yet</Badge>}
                    </HStack>
                    <Text fontSize="sm" color="var(--color-text-muted)" mb={2}>
                        SQLite, <Mono>{local.path}</Mono>: {local.description}.
                    </Text>
                    {local.error && <Text fontSize="sm" color="var(--color-status-failed)">{local.error}</Text>}
                    {local.tables.length > 0 && <TablesTable tables={local.tables} />}
                </Box>
            ))}
        </Section>
    );
};

// ─── SSH ────────────────────────────────────────────────────────────

const DiffView: React.FC<{ diff: string }> = ({ diff }) => (
    <Box
        as="pre"
        fontFamily="mono"
        fontSize="xs"
        p={3}
        borderWidth="1px"
        borderColor="var(--color-border)"
        borderRadius="md"
        bg="var(--color-log-stdout-bg)"
        color="var(--color-log-stdout-text)"
        maxH="420px"
        overflow="auto"
        whiteSpace="pre"
    >
        {diff.split('\n').map((line, i) => {
            const color = line.startsWith('+++') || line.startsWith('---')
                ? 'var(--color-text-muted)'
                : line.startsWith('+') ? 'var(--color-status-running)'
                : line.startsWith('-') ? 'var(--color-status-failed)'
                : line.startsWith('@@') ? 'var(--color-primary)'
                : undefined;
            return <Box as="span" key={i} display="block" color={color}>{line || ' '}</Box>;
        })}
    </Box>
);

/** The hosts of a plugin the user has entries for: whose options are used (the user's win) */
const HostMerges: React.FC<{ hosts: SshHostMerge[]; plugin: string }> = ({ hosts, plugin }) => {
    const merged = hosts.filter(h => h.source !== null && Object.keys(h.yours).length > 0);
    if (!merged.length) return null;
    const options = (values: Record<string, string>) =>
        Object.entries(values).map(([key, value]) => `${key} ${value}`).join(', ') || '—';
    return (
        <Box overflowX="auto">
            <Text fontSize="sm" color="var(--color-text)" mb={1}>
                Merged with your own entries, which win and are not changed:
            </Text>
            <Table.Root size="sm" variant="outline">
                <Table.Header>
                    <Table.Row>
                        {['Host', 'Yours', `From ${plugin}`].map(h => <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>)}
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {merged.map(h => (
                        <Table.Row key={h.alias}>
                            <Table.Cell fontFamily="mono" fontSize="xs">
                                {h.alias}{h.source !== h.alias && <Text color="var(--color-text-muted)">your Host {h.source}</Text>}
                            </Table.Cell>
                            <Table.Cell fontFamily="mono" fontSize="xs">{options(h.yours)}</Table.Cell>
                            <Table.Cell fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">{options(h.plugin)}</Table.Cell>
                        </Table.Row>
                    ))}
                </Table.Body>
            </Table.Root>
        </Box>
    );
};

const PluginBlock: React.FC<{
    plugin: SshPluginStatus;
    file: string;
    writable: boolean;
    onChanged: () => void;
}> = ({ plugin, file, writable, onChanged }) => {
    const [values, setValues] = useState<Record<string, string>>({ ...plugin.inferred, ...plugin.values });
    const [dedupe, setDedupe] = useState(false);
    const [plan, setPlan] = useState<SshPlan | null>(null);
    useEffect(() => { setValues({ ...plugin.inferred, ...plugin.values }); setPlan(null); }, [plugin, file]);

    const request = (action: 'install' | 'remove') => ({
        file,
        plugins: [plugin.name],
        ...(action === 'install' ? { values, dedupe } : {}),
    });

    const preview = useMutation({
        mutationFn: (action: 'install' | 'remove') => planSshConfig({ ...request(action), action }),
        onSuccess: setPlan,
        onError: fail('Preview failed'),
    });
    const apply = useMutation({
        mutationFn: (p: SshPlan) =>
            (p.action === 'install' ? installSshConfig : removeSshConfig)({ ...request(p.action), base: p.base }),
        onSuccess: (out) => {
            setPlan(null);
            onChanged();
            toaster.create({
                title: out.written ? `${out.action === 'install' ? 'Installed' : 'Removed'} bujang:${plugin.name}` : 'Nothing to change',
                description: [out.backup ? `backup: ${out.backup}` : '', ...(out.alias_failures || []).map(f => `ssh -G ${f}`)].filter(Boolean).join('\n'),
                type: out.alias_failures?.length ? 'warning' : 'success',
                closable: true,
            });
        },
        onError: fail('Could not write the ssh config'),
    });

    const missing = plugin.placeholders.filter(p => !values[p]?.trim());
    const status = plugin.installed
        ? plugin.up_to_date
            ? <Badge colorPalette="green">installed {plugin.installed_version}</Badge>
            : <Badge colorPalette="yellow">installed {plugin.installed_version}, update available</Badge>
        : <Badge>not installed</Badge>;

    return (
        <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" p={4}>
            <VStack align="stretch" gap={3}>
                <HStack justify="space-between" wrap="wrap" gap={2}>
                    <HStack gap={2}>
                        <Text fontWeight="semibold" color="var(--color-text)">{plugin.name}</Text>
                        {plugin.version && <Text fontSize="sm" color="var(--color-text-muted)">{plugin.version}</Text>}
                        {status}
                        {plugin.line && <Text fontSize="xs" color="var(--color-text-muted)">line {plugin.line}</Text>}
                    </HStack>
                    <Text fontSize="xs" color="var(--color-text-muted)">hosts: {plugin.aliases.join(', ') || '—'}</Text>
                </HStack>

                {plugin.duplicates > 0 && (
                    <Text fontSize="sm" color="var(--color-status-pending)">
                        {plugin.duplicates} more bujang:{plugin.name} block(s) in the file: dedupe removes them.
                    </Text>
                )}
                <HostMerges hosts={plan?.action === 'install' ? plan.hosts : plugin.hosts} plugin={plugin.name} />

                {plugin.placeholders.length > 0 && (
                    <Grid templateColumns={{ base: '1fr', md: 'repeat(2, minmax(0, 1fr))' }} gap={3}>
                        {plugin.placeholders.map(name => (
                            <Field.Root key={name}>
                                <Field.Label fontFamily="mono" fontSize="xs" color="var(--color-text)">{name}</Field.Label>
                                <Input
                                    {...inputStyle}
                                    size="sm"
                                    value={values[name] ?? ''}
                                    disabled={!writable}
                                    placeholder="one word"
                                    onChange={(e) => { setValues(v => ({ ...v, [name]: e.target.value.trim() })); setPlan(null); }}
                                />
                            </Field.Root>
                        ))}
                    </Grid>
                )}

                {plugin.duplicates > 0 && <HStack gap={3} wrap="wrap">
                    <Checkbox.Root checked={dedupe} onCheckedChange={(e) => { setDedupe(!!e.checked); setPlan(null); }}>
                        <Checkbox.HiddenInput />
                        <Checkbox.Control />
                        <Checkbox.Label color="var(--color-text)" fontSize="sm">
                            Dedupe: drop the other copies of the block
                        </Checkbox.Label>
                    </Checkbox.Root>
                </HStack>}

                <HStack gap={2} wrap="wrap">
                    <Button size="sm" colorPalette="blue" variant="outline" disabled={missing.length > 0}
                            loading={preview.isPending && preview.variables === 'install'} onClick={() => preview.mutate('install')}>
                        Preview {plugin.installed ? 'update' : 'install'}
                    </Button>
                    {plugin.installed && (
                        <Button size="sm" colorPalette="red" variant="outline"
                                loading={preview.isPending && preview.variables === 'remove'} onClick={() => preview.mutate('remove')}>
                            Preview remove
                        </Button>
                    )}
                    {missing.length > 0 && (
                        <Text fontSize="xs" color="var(--color-text-muted)">values needed: {missing.join(', ')}</Text>
                    )}
                </HStack>

                {plan && (
                    <VStack align="stretch" gap={2}>
                        {plan.messages.map(m => <Text key={m} fontSize="sm" color="var(--color-text)">{m}</Text>)}
                        {plan.warnings.map(w => <Text key={w} fontSize="sm" color="var(--color-status-pending)">warning: {w}</Text>)}
                        {plan.changed ? <DiffView diff={plan.diff} /> : <Text fontSize="sm" color="var(--color-text-muted)">{plan.file}: up to date, nothing to write.</Text>}
                        <HStack gap={2}>
                            {plan.changed && (
                                <Tooltip content={writable ? `Back up ${plan.file}, then write it` : 'Read-only server'} showArrow>
                                    <Button size="sm" colorPalette={plan.action === 'remove' ? 'red' : 'blue'} disabled={!writable}
                                            loading={apply.isPending} onClick={() => apply.mutate(plan)}>
                                        Apply {plan.action}
                                    </Button>
                                </Tooltip>
                            )}
                            <Button size="sm" variant="ghost" onClick={() => setPlan(null)}>Cancel</Button>
                            {plan.changed && <Text fontSize="xs" color="var(--color-text-muted)">The file is backed up first (.bujang-&lt;date&gt;.bak).</Text>}
                        </HStack>
                    </VStack>
                )}
            </VStack>
        </Box>
    );
};

const SSH_COLORS: Record<string, string> = { ok: 'green', auth: 'orange', hostkey: 'orange', timeout: 'yellow', jump: 'orange' };

const SshResults: React.FC<{ results: SshCheckResult[] }> = ({ results }) => (
    <Box overflowX="auto">
        <Table.Root size="sm" variant="outline">
            <Table.Header>
                <Table.Row>
                    {['Host', 'Cluster', 'ssh', 'Master', 'Slurm', 'Workdir', 'Latency'].map(h => (
                        <Table.ColumnHeader key={h}>{h}</Table.ColumnHeader>
                    ))}
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {results.map(r => (
                    <React.Fragment key={r.host}>
                        <Table.Row>
                            <Table.Cell fontFamily="mono" fontSize="xs">{r.host}</Table.Cell>
                            <Table.Cell>{r.cluster}</Table.Cell>
                            <Table.Cell><Badge colorPalette={SSH_COLORS[r.ssh] || 'red'}>{r.ssh}</Badge></Table.Cell>
                            <Table.Cell fontSize="xs">{r.master}</Table.Cell>
                            <Table.Cell fontSize="xs">{r.slurm}</Table.Cell>
                            <Table.Cell fontSize="xs">{r.workdir}</Table.Cell>
                            <Table.Cell fontSize="xs">{r.latency != null ? `${Math.round(r.latency * 1000)} ms` : '—'}</Table.Cell>
                        </Table.Row>
                        {(r.message || r.hints.length > 0) && (
                            <Table.Row>
                                <Table.Cell colSpan={7} pt={0} borderTopWidth={0}>
                                    {r.message && <Text fontSize="xs" color={r.ok ? 'var(--color-text-muted)' : 'var(--color-status-failed)'}>{r.message}</Text>}
                                    {r.hints.map(h => <Text key={h} fontSize="xs" color="var(--color-text-muted)">hint: {h}</Text>)}
                                </Table.Cell>
                            </Table.Row>
                        )}
                    </React.Fragment>
                ))}
            </Table.Body>
        </Table.Root>
    </Box>
);

/**
 * `testOne`: the test starts on one cluster (the default one) instead of all (the setup guide). Testing
 * one cluster opens its shared connection first when none is open (the login dialog, two-factor prompts
 * included), then tests through it; all clusters: read only, never prompts.
 */
export const SshCard: React.FC<{ info: SettingsInfo; testOne?: boolean }> = ({ info, testOne = false }) => {
    const [fileInput, setFileInput] = useState('');
    const [file, setFile] = useState('');
    const [cluster, setCluster] = useState(() =>
        testOne ? (info.general.default_cluster || info.general.clusters[0] || '') : '',
    );
    const gate = useSshConnectGate();
    const [timeout, setTimeoutValue] = useState(10);

    const { data: ssh, isLoading, error, refetch } = useQuery<SshSettings>({
        queryKey: ['bujang-settings-ssh', file],
        queryFn: () => getSshSettings(file || undefined),
    });
    useEffect(() => { if (ssh && !fileInput) setFileInput(ssh.file); }, [ssh, fileInput]);

    const test = useMutation<SshTestResponse>({
        mutationFn: () => testSshConnections({ clusters: cluster ? [cluster] : [], timeout, file: file || undefined }),
        onError: fail('The connection test failed'),
    });

    return (
        <Section
            id="ssh"
            icon={<LuTerminal />}
            title="SSH"
            subtitle={<>The ssh config entries the plugins ship, like <Code fontSize="xs">bujang ssh</Code>.</>}
        >
            <Steps
                steps={[
                    {
                        title: 'Fill in your values',
                        body: <>In each plugin below, give the values it asks for (your cluster username, ...).</>,
                    },
                    {
                        title: 'Preview, then apply',
                        body: <>
                            <b>Preview install</b> shows what changes in your ssh config, <b>Apply install</b> writes
                            it (the file is backed up first).
                        </>,
                    },
                    {
                        title: 'Test a connection',
                        body: <>
                            <b>Test</b> at the bottom of this card checks ssh, Slurm and the remote folder of a cluster;
                            each failure comes with a hint. On a cluster with two-factor authentication it logs in
                            first (approve the prompt): bujang then reuses that connection.
                        </>,
                    },
                ]}
            />
            <Field.Root>
                <Field.Label color="var(--color-text)">ssh config file</Field.Label>
                <HStack w="100%">
                    <Input {...inputStyle} size="sm" fontFamily="mono" value={fileInput} onChange={(e) => setFileInput(e.target.value)}
                           onKeyDown={(e) => { if (e.key === 'Enter') setFile(fileInput); }} />
                    <Button size="sm" variant="outline" onClick={() => setFile(fileInput)}>Load</Button>
                    {ssh && fileInput !== ssh.default_file && (
                        <Button size="sm" variant="ghost" onClick={() => { setFileInput(ssh.default_file); setFile(''); }}>Default</Button>
                    )}
                </HStack>
                {ssh && !ssh.exists && <Field.HelperText color="var(--color-text-muted)">The file does not exist yet: install creates it (mode 0600).</Field.HelperText>}
            </Field.Root>

            {isLoading && <Spinner />}
            {error && <Text fontSize="sm" color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {ssh?.error && <Text fontSize="sm" color="var(--color-status-failed)">{ssh.error}</Text>}
            {ssh && ssh.plugins.length === 0 && (
                <Text fontSize="sm" color="var(--color-text-muted)">No loaded plugin ships an ssh config.</Text>
            )}
            {ssh?.plugins.map(p => (
                <PluginBlock key={p.name} plugin={p} file={ssh.file} writable={info.writable} onChanged={() => refetch()} />
            ))}
            {ssh && ssh.other_blocks.length > 0 && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    Other bujang blocks in the file (plugins not loaded): {ssh.other_blocks.map(b => b.name).join(', ')}
                </Text>
            )}

            <Box borderTopWidth="1px" borderColor="var(--color-border)" pt={4}>
                <SubHeading>Test the connections</SubHeading>
                <Text fontSize="sm" color="var(--color-text-muted)" mb={3}>
                    One cluster: when its connection is not open yet, you log in first (two-factor prompts included),
                    then the test runs through that connection. All clusters: read only, never prompts (BatchMode),
                    so a cluster with MFA passes only once its connection is open.
                </Text>
                <HStack gap={2} wrap="wrap">
                    <NativeSelect.Root size="sm" w="200px">
                        <NativeSelect.Field {...inputStyle} value={cluster} onChange={(e) => setCluster(e.target.value)}>
                            <option value="">All clusters</option>
                            {info.general.clusters.map(c => <option key={c} value={c}>{c}</option>)}
                        </NativeSelect.Field>
                        <NativeSelect.Indicator />
                    </NativeSelect.Root>
                    <HStack gap={1}>
                        <Text fontSize="sm" color="var(--color-text-muted)">timeout</Text>
                        <Input {...inputStyle} size="sm" type="number" w="70px" min={1} max={60} value={timeout}
                               onChange={(e) => setTimeoutValue(Math.min(60, Math.max(1, Number(e.target.value) || 10)))} />
                        <Text fontSize="sm" color="var(--color-text-muted)">s</Text>
                    </HStack>
                    <Button
                        size="sm"
                        colorPalette="blue"
                        loading={test.isPending}
                        loadingText="Testing"
                        onClick={() => (cluster ? gate.ensure(cluster, () => test.mutate()) : test.mutate())}
                    >
                        <LuPlugZap /> Test
                    </Button>
                </HStack>
                {gate.dialog}
                {test.data && (
                    <Box mt={3}>
                        <Text fontSize="sm" mb={2} color={test.data.ok ? 'var(--color-status-running)' : 'var(--color-status-failed)'}>
                            {test.data.ok ? 'Every host passes.' : 'Some hosts fail: see the hints.'}
                        </Text>
                        <SshResults results={test.data.results} />
                    </Box>
                )}
            </Box>
        </Section>
    );
};

// ─── Secrets ────────────────────────────────────────────────────────

const SECRET_NAME = /^\w+$/;

export const SecretsCard: React.FC<{ writable: boolean }> = ({ writable }) => {
    const queryClient = useQueryClient();
    const { data, isLoading, error } = useQuery<SettingsSecrets>({
        queryKey: ['bujang-settings-secrets'],
        queryFn: getSettingsSecrets,
    });
    const [name, setName] = useState('');
    const [value, setValue] = useState('');
    const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
    const refresh = () => queryClient.invalidateQueries({ queryKey: ['bujang-settings-secrets'] });

    const save = useMutation({
        mutationFn: () => setSlurmSecret(name, value),
        onSuccess: () => {
            toaster.create({ title: `Saved ${name}`, description: `Use it as {{ secrets.${name} }}`, type: 'success' });
            setName('');
            setValue('');
            refresh();
        },
        onError: fail('Could not save the secret'),
    });
    const remove = useMutation({
        mutationFn: (n: string) => deleteSlurmSecret(n),
        onSuccess: (_, n) => { toaster.create({ title: `Deleted ${n}`, type: 'success' }); setConfirmDelete(null); refresh(); },
        onError: fail('Could not delete the secret'),
    });

    const exists = !!data?.secrets.some(s => s.name === name);
    const validName = SECRET_NAME.test(name);

    return (
        <Section
            id="secrets"
            icon={<LuKeyRound />}
            title="Secrets"
            subtitle={<>Used in job scripts as <Code fontSize="xs">{'{{ secrets.NAME }}'}</Code>. Values are never shown.</>}
        >
            {isLoading && <Spinner />}
            {error && <Text fontSize="sm" color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {data && !writable && data.editable && (
                <Text fontSize="sm" color="var(--color-text-muted)">
                    Secrets stay editable on a read-only server: they use the /secrets routes the host already serves.
                </Text>
            )}
            {data && (
                <>
                    <KV
                        rows={[
                            ['File', data.file ? <Mono>{data.file}</Mono> : <Text color="var(--color-text-muted)">secrets.toml (edit it by hand)</Text>],
                            [
                                'Lookup order',
                                <HStack key="p" gap={1} wrap="wrap">
                                    {data.providers.map(p => (
                                        <Badge key={p.name} size="sm" variant={p.available ? 'subtle' : 'outline'}>{p.kind}</Badge>
                                    ))}
                                </HStack>,
                            ],
                        ]}
                    />
                    {data.secrets.length === 0 ? (
                        <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">No secret yet.</Text>
                    ) : (
                        <Table.Root size="sm" variant="outline">
                            <Table.Header>
                                <Table.Row>
                                    <Table.ColumnHeader>Name</Table.ColumnHeader>
                                    <Table.ColumnHeader>Source</Table.ColumnHeader>
                                    <Table.ColumnHeader />
                                </Table.Row>
                            </Table.Header>
                            <Table.Body>
                                {data.secrets.map(s => (
                                    <Table.Row key={s.name}>
                                        <Table.Cell fontFamily="mono" fontSize="xs">{s.name}</Table.Cell>
                                        <Table.Cell>
                                            <HStack gap={1}>
                                                <Badge size="sm" variant="subtle">{s.source}</Badge>
                                                {s.env_shadowed && (
                                                    <Tooltip content={`The environment variable ${s.name} is set: it wins over the file`} showArrow>
                                                        <Badge size="sm" colorPalette="orange">env shadows it</Badge>
                                                    </Tooltip>
                                                )}
                                            </HStack>
                                        </Table.Cell>
                                        <Table.Cell textAlign="end">
                                            {data.editable && s.source === 'file' && (
                                                confirmDelete === s.name ? (
                                                    <HStack gap={1} justify="end">
                                                        <Button size="xs" colorPalette="red" loading={remove.isPending} onClick={() => remove.mutate(s.name)}>Delete</Button>
                                                        <Button size="xs" variant="ghost" onClick={() => setConfirmDelete(null)}>Cancel</Button>
                                                    </HStack>
                                                ) : (
                                                    <Button size="xs" variant="ghost" aria-label={`Delete ${s.name}`} onClick={() => setConfirmDelete(s.name)}>
                                                        <LuTrash2 />
                                                    </Button>
                                                )
                                            )}
                                        </Table.Cell>
                                    </Table.Row>
                                ))}
                            </Table.Body>
                        </Table.Root>
                    )}
                    {data.editable && (
                        <Box as="form" onSubmit={(e: React.FormEvent) => { e.preventDefault(); if (validName && value) save.mutate(); }}>
                            <SubHeading>Add or replace</SubHeading>
                            <HStack gap={2} mt={2} wrap="wrap" align="start">
                                <Input {...inputStyle} size="sm" w="220px" fontFamily="mono" placeholder="NAME (letters, digits, _)"
                                       value={name} onChange={(e) => setName(e.target.value.trim())} autoComplete="off" />
                                <Input {...inputStyle} size="sm" w="260px" type="password" placeholder="value" value={value}
                                       onChange={(e) => setValue(e.target.value)} autoComplete="new-password" />
                                <Button size="sm" colorPalette="blue" type="submit" disabled={!validName || !value} loading={save.isPending}>
                                    {exists ? 'Replace' : 'Add'}
                                </Button>
                            </HStack>
                            {name && !validName && <Text fontSize="xs" mt={1} color="var(--color-status-failed)">letters, digits and _ only</Text>}
                            {exists && <Text fontSize="xs" mt={1} color="var(--color-text-muted)">{name} exists: its value is replaced.</Text>}
                        </Box>
                    )}
                </>
            )}
        </Section>
    );
};

// ─── Agents (MCP) ───────────────────────────────────────────────────

/** mcp_instructions: what the MCP server tells the agents when they connect */
const McpCard: React.FC<{ info: SettingsInfo }> = ({ info }) => {
    const queryClient = useQueryClient();
    const field = info.fields.mcp_instructions;
    const fallback = info.general.mcp.default_instructions;
    const initial = field.value ?? fallback;
    const [text, setText] = useState(initial);
    useEffect(() => setText(initial), [initial]);

    const save = useMutation({
        // the default text sent back: nothing to keep in the user file
        mutationFn: (value: string | null) =>
            updateSettings({ mcp_instructions: value && value.trim() !== fallback.trim() ? value : null }),
        onSuccess: (out) => {
            queryClient.setQueryData(SETTINGS_KEY, out.settings);
            toaster.create({
                title: 'Agent instructions saved',
                description: out.applied.length
                    ? 'Agents get them from their next connection.'
                    : 'They are overridden: see the badges.',
                type: 'success',
            });
        },
        onError: fail('Could not save the agent instructions'),
    });

    const editable = info.writable && !!info.user_file.path && !field.overridden && field.editable;
    const isDefault = field.value == null;
    return (
        <Section
            id="mcp"
            icon={<LuBot />}
            title="Agents (MCP)"
            subtitle={<>
                What the MCP server tells an agent when it connects: how to use the tools, what to log, your house
                rules. It is sent at the start of every agent session, keep it short. Sessions already open keep the
                instructions they started with.
            </>}
        >
            <Field.Root>
                <HStack justify="space-between" w="100%" wrap="wrap" gap={2}>
                    <Field.Label color="var(--color-text)">
                        Instructions (<Mono>mcp_instructions</Mono>){isDefault ? ', the default ones' : ''}
                    </Field.Label>
                    <FieldBadges field={field} />
                </HStack>
                <Textarea
                    {...inputStyle}
                    size="sm"
                    fontFamily="mono"
                    rows={8}
                    value={text}
                    maxLength={4000}
                    disabled={!editable || save.isPending}
                    onChange={(e) => setText(e.target.value)}
                />
                <Field.HelperText color="var(--color-text-muted)">
                    {text.length} / 4000 characters. Empty or unchanged: the default instructions.
                </Field.HelperText>
            </Field.Root>
            <HStack gap={2}>
                <Button
                    size="sm"
                    colorPalette="blue"
                    disabled={!editable || text === initial || save.isPending}
                    loading={save.isPending}
                    onClick={() => save.mutate(text)}
                >
                    Save
                </Button>
                <Button
                    size="sm"
                    variant="outline"
                    disabled={!editable || isDefault || save.isPending}
                    onClick={() => save.mutate(null)}
                >
                    Back to the default
                </Button>
            </HStack>
        </Section>
    );
};

// ─── Page ───────────────────────────────────────────────────────────

export const SettingsView: React.FC = () => {
    usePageTitle('Settings');
    const paths = useBujangPaths();
    const { data: info, isLoading, error } = useQuery<SettingsInfo>({ queryKey: SETTINGS_KEY, queryFn: getSettings });
    useHashScroll(!!info);

    return (
        <Box p={6} maxW="1100px">
            <HStack mb={2} gap={3} color="var(--color-text)">
                <LuSettings size={24} />
                <Heading size="lg">Settings</Heading>
                {info && (info.writable
                    ? <Badge colorPalette="green" variant="subtle">editable</Badge>
                    : <Badge variant="outline"><LuLock /> read-only</Badge>)}
            </HStack>
            <Text mb={3} color="var(--color-text-muted)">
                Where bujang keeps the jobs, its database, the ssh setup of the clusters and the secrets of the scripts.
            </Text>
            <HStack mb={6} gap={2} wrap="wrap" fontSize="sm">
                {SECTIONS.map(s => (
                    <Link key={s.id} to={paths.settings(s.id)}>
                        <Badge variant="outline" cursor="pointer">{s.label}</Badge>
                    </Link>
                ))}
            </HStack>
            {isLoading && <Spinner />}
            {error && <Text color="var(--color-status-failed)">{errorMessage(error)}</Text>}
            {info && (
                <VStack align="stretch" gap={6}>
                    {!info.writable && <ReadOnlyNote reason={info.read_only_reason} />}
                    <GeneralCard info={info} />
                    <DisplayCard info={info} />
                    <SshCard info={info} />
                    <SecretsCard writable={info.writable} />
                    <FoldersCard info={info} />
                    <DatabaseCard info={info} />
                    <McpCard info={info} />
                </VStack>
            )}
        </Box>
    );
};

export default SettingsView;
