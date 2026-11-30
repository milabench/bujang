import React, { useEffect, useRef, useState } from 'react';
import { Badge, Box, Button, Code, Dialog, HStack, IconButton, Input, Spinner, Table, Text, VStack } from '@chakra-ui/react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { LuCircleCheck, LuCircleX, LuEye, LuEyeOff, LuPlug } from 'react-icons/lu';
import { answerSshLogin, cancelSshLogin, getSshConnections, getSshLogin, startSshLogin } from '../api';
import type { ApiError, SshConnection, SshConnections, SshLogin } from '../types';
import { toaster } from '../toast';

export const SSH_CONNECTIONS_KEY = ['ssh-connections'];

const ACTIVE = ['starting', 'prompt', 'waiting'];

const errorMessage = (error: unknown) => (error as ApiError)?.message || String(error);

const inputStyle = {
    bg: 'var(--color-input-bg)',
    borderColor: 'var(--color-input-border)',
    color: 'var(--color-text)',
} as const;

/** The state of a host's shared connection as a badge */
export const MasterBadge: React.FC<{ master: SshConnection['master'] }> = ({ master }) => {
    if (master === 'open') return <Badge colorPalette="green" variant="subtle">connected</Badge>;
    if (master === 'none') {
        return (
            <Badge colorPalette="gray" variant="subtle" title="The ssh config keeps no shared connection (ControlMaster) for this host: each ssh connects on its own">
                no shared connection
            </Badge>
        );
    }
    return <Badge colorPalette="orange" variant="subtle">not connected</Badge>;
};

/** One login in progress: the prompt of ssh (MFA passcode, password, host key) and its answer */
const LoginPanel: React.FC<{
    login: SshLogin;
    onRetry: () => void;
    onCancel: () => void;
}> = ({ login, onRetry, onCancel }) => {
    const [answer, setAnswer] = useState('');
    const [show, setShow] = useState(false);
    const inputRef = useRef<HTMLInputElement>(null);
    const send = useMutation({
        mutationFn: (text: string) => answerSshLogin(login.id, text),
        onSuccess: () => setAnswer(''),
        onError: (error) => toaster.create({ title: 'Could not send the answer', description: errorMessage(error), type: 'error' }),
    });

    // a new prompt: focus the input
    useEffect(() => {
        if (login.state === 'prompt') inputRef.current?.focus();
    }, [login.state, login.prompts]);

    const info = login.info.filter(line => line.trim() !== (login.prompt || '').trim());
    const submit = () => { if (answer && !send.isPending) send.mutate(answer); };

    return (
        <Box borderWidth="1px" borderColor="var(--color-border)" borderRadius="md" p={4}>
            <VStack align="stretch" gap={3}>
                <HStack justify="space-between">
                    <Text fontWeight="semibold" color="var(--color-text)">
                        {login.cluster ? `${login.cluster} · ` : ''}<Code fontSize="sm">{login.host}</Code>
                    </Text>
                    {ACTIVE.includes(login.state) && login.state !== 'prompt' && (
                        <HStack gap={2} color="var(--color-text-muted)" fontSize="sm">
                            <Spinner size="xs" />
                            <Text>{login.state === 'starting' ? 'connecting…' : 'checking the answer…'}</Text>
                        </HStack>
                    )}
                </HStack>

                {info.length > 0 && (
                    <Box as="pre" fontFamily="mono" fontSize="xs" whiteSpace="pre-wrap" bg="var(--color-bg-subtle, rgba(127,127,127,0.08))"
                         p={2} borderRadius="sm" maxH="160px" overflowY="auto" color="var(--color-text-muted)">
                        {info.join('\n')}
                    </Box>
                )}

                {login.state === 'prompt' && login.kind === 'confirm' && (
                    <VStack align="stretch" gap={2}>
                        <Text fontSize="sm" whiteSpace="pre-wrap" color="var(--color-text)">{login.prompt}</Text>
                        <HStack>
                            <Button size="sm" colorPalette="blue" loading={send.isPending} onClick={() => send.mutate('yes')}>Yes</Button>
                            <Button size="sm" variant="outline" disabled={send.isPending} onClick={() => send.mutate('no')}>No</Button>
                        </HStack>
                    </VStack>
                )}

                {login.state === 'prompt' && login.kind !== 'confirm' && (
                    <VStack align="stretch" gap={2}>
                        <Text fontSize="sm" whiteSpace="pre-wrap" color="var(--color-text)">{login.prompt}</Text>
                        <HStack>
                            <Input
                                {...inputStyle}
                                ref={inputRef}
                                size="sm"
                                fontFamily="mono"
                                type={show ? 'text' : 'password'}
                                autoComplete="one-time-code"
                                value={answer}
                                onChange={(e) => setAnswer(e.target.value)}
                                onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}
                            />
                            <IconButton size="sm" variant="ghost" aria-label={show ? 'Hide' : 'Show'} onClick={() => setShow(s => !s)}>
                                {show ? <LuEyeOff /> : <LuEye />}
                            </IconButton>
                            <Button size="sm" colorPalette="blue" loading={send.isPending} disabled={!answer} onClick={submit}>
                                Send
                            </Button>
                        </HStack>
                        <Text fontSize="xs" color="var(--color-text-muted)">
                            Handed to ssh only: bujang never stores or logs it.
                        </Text>
                    </VStack>
                )}

                {login.state === 'ok' && (
                    <HStack gap={2} color="var(--color-status-running, green)">
                        <LuCircleCheck />
                        <Text fontSize="sm">{login.message || 'connected'}</Text>
                    </HStack>
                )}
                {(login.state === 'failed' || login.state === 'cancelled') && (
                    <HStack gap={2} justify="space-between">
                        <HStack gap={2} color="var(--color-status-failed, red)">
                            <LuCircleX />
                            <Text fontSize="sm">{login.message || login.state}</Text>
                        </HStack>
                        <Button size="xs" variant="outline" onClick={onRetry}>Retry</Button>
                    </HStack>
                )}

                {ACTIVE.includes(login.state) && (
                    <HStack justify="flex-end">
                        <Button size="xs" variant="ghost" onClick={onCancel}>Cancel</Button>
                    </HStack>
                )}
            </VStack>
        </Box>
    );
};

export interface SshConnectDialogProps {
    open: boolean;
    onClose: () => void;
    /** Start the login to this cluster's login node right away (submit to a cluster not connected yet) */
    cluster?: string | null;
    /** The login to `cluster` succeeded: the dialog closes itself */
    onConnected?: () => void;
}

/**
 * Open the shared ssh connection (ControlMaster) of the clusters: the hosts and their state, a
 * Connect button each; the prompts of ssh (MFA passcode / Duo option, password, host key) are
 * answered here. Every other ssh of bujang reuses the connection and never prompts.
 */
export const SshConnectDialog: React.FC<SshConnectDialogProps> = ({ open, onClose, cluster, onConnected }) => {
    const queryClient = useQueryClient();
    const [loginId, setLoginId] = useState<string | null>(null);
    const autoStarted = useRef(false);

    const { data: connections, isLoading, error } = useQuery<SshConnections>({
        queryKey: SSH_CONNECTIONS_KEY,
        queryFn: () => getSshConnections(),
        enabled: open,
        refetchOnWindowFocus: false,
    });

    const { data: login } = useQuery<SshLogin>({
        queryKey: ['ssh-login', loginId],
        queryFn: () => getSshLogin(loginId as string),
        enabled: open && !!loginId,
        refetchInterval: (q) => (q.state.data && !ACTIVE.includes(q.state.data.state) ? false : 1000),
        refetchOnWindowFocus: false,
    });

    const start = useMutation({
        mutationFn: startSshLogin,
        onSuccess: (data) => {
            queryClient.setQueryData(['ssh-login', data.id], data);
            setLoginId(data.id);
        },
        onError: (err) => toaster.create({ title: 'Could not start the ssh login', description: errorMessage(err), type: 'error' }),
    });

    // submit flow: connect to the cluster at once
    useEffect(() => {
        if (open && cluster && !autoStarted.current) {
            autoStarted.current = true;
            start.mutate({ cluster });
        }
        if (!open) {
            autoStarted.current = false;
            setLoginId(null);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps -- once per opening
    }, [open, cluster]);

    // the outcome: refresh the states; the submit flow goes on by itself
    const lastState = useRef<string | null>(null);
    useEffect(() => {
        if (!login || login.state === lastState.current) return;
        lastState.current = login.state;
        if (!ACTIVE.includes(login.state)) queryClient.invalidateQueries({ queryKey: SSH_CONNECTIONS_KEY });
        if (login.state === 'ok' && cluster && login.cluster === cluster && onConnected) onConnected();
    }, [login, cluster, onConnected, queryClient]);

    const close = () => {
        // a login still waiting for an answer gives up (the connections already open stay)
        if (login && ACTIVE.includes(login.state)) cancelSshLogin(login.id).catch(() => undefined);
        onClose();
    };

    const connect = (c: SshConnection) => start.mutate({ host: c.host, cluster: c.cluster });
    const busy = !!login && ACTIVE.includes(login.state);
    const hosts = connections?.hosts || [];

    return (
        <Dialog.Root open={open} onOpenChange={(d) => { if (!d.open) close(); }} size="lg">
            <Dialog.Backdrop />
            <Dialog.Positioner>
                <Dialog.Content>
                    <Dialog.Header>
                        <Dialog.Title>{cluster ? `Connect to ${cluster}` : 'Connect to the clusters'}</Dialog.Title>
                        <Dialog.CloseTrigger />
                    </Dialog.Header>
                    <Dialog.Body>
                        <VStack align="stretch" gap={4}>
                            <Text fontSize="sm" color="var(--color-text-muted)">
                                {cluster
                                    ? `${cluster} has no open connection: log in once (two-factor authentication included), then the job is submitted.`
                                    : 'Log in once per cluster (two-factor authentication included): bujang reuses the connection for every ssh, rsync and scp until it expires.'}
                            </Text>

                            {login && (
                                <LoginPanel
                                    login={login}
                                    onRetry={() => start.mutate({ host: login.host, cluster: login.cluster || undefined })}
                                    onCancel={() => cancelSshLogin(login.id).catch(() => undefined)}
                                />
                            )}

                            {connections && !connections.writable && (
                                <Text fontSize="sm" color="var(--color-status-failed)">
                                    {connections.read_only_reason || 'This server cannot open ssh connections.'}
                                </Text>
                            )}
                            {isLoading && <Spinner />}
                            {error && <Text fontSize="sm" color="var(--color-status-failed)">{errorMessage(error)}</Text>}
                            {connections && hosts.length === 0 && (
                                <Text fontSize="sm" color="var(--color-text-muted)">No cluster reached over ssh.</Text>
                            )}

                            {!cluster && hosts.length > 0 && (
                                <Table.Root size="sm">
                                    <Table.Header>
                                        <Table.Row>
                                            <Table.ColumnHeader>Cluster</Table.ColumnHeader>
                                            <Table.ColumnHeader>Host</Table.ColumnHeader>
                                            <Table.ColumnHeader>State</Table.ColumnHeader>
                                            <Table.ColumnHeader />
                                        </Table.Row>
                                    </Table.Header>
                                    <Table.Body>
                                        {hosts.map(c => (
                                            <Table.Row key={`${c.cluster}/${c.host}`}>
                                                <Table.Cell>{c.cluster}</Table.Cell>
                                                <Table.Cell fontFamily="mono" fontSize="xs">
                                                    {c.host}
                                                    {!c.login_node && <Badge ml={2} size="xs" variant="outline">data mover</Badge>}
                                                </Table.Cell>
                                                <Table.Cell><MasterBadge master={c.master} /></Table.Cell>
                                                <Table.Cell textAlign="end">
                                                    <Button
                                                        size="xs"
                                                        variant={c.master === 'open' ? 'ghost' : 'outline'}
                                                        disabled={!connections?.writable || busy || start.isPending}
                                                        loading={start.isPending && start.variables?.host === c.host}
                                                        onClick={() => connect(c)}
                                                    >
                                                        <LuPlug /> {c.master === 'open' ? 'Check' : 'Connect'}
                                                    </Button>
                                                </Table.Cell>
                                            </Table.Row>
                                        ))}
                                    </Table.Body>
                                </Table.Root>
                            )}
                        </VStack>
                    </Dialog.Body>
                    <Dialog.Footer>
                        <Button variant="outline" onClick={close}>Close</Button>
                    </Dialog.Footer>
                </Dialog.Content>
            </Dialog.Positioner>
        </Dialog.Root>
    );
};

/** The "Connect" button of the jobs page: how many clusters are connected, opens SshConnectDialog */
export const SshConnectButton: React.FC = () => {
    const [open, setOpen] = useState(false);
    const { data } = useQuery<SshConnections>({
        queryKey: SSH_CONNECTIONS_KEY,
        queryFn: () => getSshConnections(),
        refetchInterval: 60000,
        refetchOnWindowFocus: false,
        retry: false,
    });
    const logins = (data?.hosts || []).filter(h => h.login_node);
    const shared = logins.filter(h => h.master !== 'none');
    const connected = shared.filter(h => h.master === 'open').length;
    const missing = shared.length - connected;

    return (
        <>
            <Button
                size="sm"
                variant="outline"
                borderRadius="full"
                onClick={() => setOpen(true)}
                title={data
                    ? `${connected} of ${shared.length} clusters connected${missing ? ': log in to the others' : ''}`
                    : 'Open the ssh connections of the clusters'}
            >
                {connected > 0 ? (
                    <>
                        <Box as="span" w="8px" h="8px" borderRadius="full" flexShrink={0}
                             bg="var(--color-status-running, #22c55e)" />
                        {connected} connected
                    </>
                ) : (
                    <>
                        <LuPlug />
                        Connect
                    </>
                )}
            </Button>
            <SshConnectDialog open={open} onClose={() => setOpen(false)} />
        </>
    );
};

/**
 * Before a submit: when the cluster's login node has no open connection, ask for a login first.
 * `ensure(cluster, go)` runs `go` now, or once the login dialog succeeded; render `dialog`.
 */
export const useSshConnectGate = () => {
    const [cluster, setCluster] = useState<string | null>(null);
    const pending = useRef<(() => void) | null>(null);

    const ensure = async (name: string, go: () => void) => {
        let state: SshConnections | null = null;
        try {
            state = await getSshConnections(name);
        } catch {
            state = null; // unknown or local cluster, no ssh: the submit says what is wrong
        }
        const host = state?.hosts.find(h => h.login_node);
        if (!state || !state.writable || !host || host.master !== 'no') {
            go();
            return;
        }
        pending.current = go;
        setCluster(name);
    };

    const dialog = (
        <SshConnectDialog
            open={!!cluster}
            cluster={cluster}
            onClose={() => { pending.current = null; setCluster(null); }}
            onConnected={() => {
                const go = pending.current;
                pending.current = null;
                setCluster(null);
                go?.();
            }}
        />
    );
    return { ensure, dialog };
};
