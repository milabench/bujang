import React, { useMemo, useState } from 'react';
import { Link as RouterLink, useSearchParams } from 'react-router-dom';
import { useBujang, useBujangPaths } from '../context';
import type { BujangPaths } from '../paths';
import {
    Box,
    VStack,
    HStack,
    Heading,
    Text,
    Badge,
    Spinner,
    Code,
    Link,
    Button,
    IconButton,
} from '@chakra-ui/react';
import { useQuery } from '@tanstack/react-query';
import { LuBot, LuCheck, LuChevronDown, LuChevronRight, LuCopy } from 'react-icons/lu';
import { Tooltip } from '../components/tooltip';
import { getAgentActivity, getAgentSessions, getSettings } from '../api';
import type { AgentEvent, AgentSession, AgentTag, SettingsInfo } from '../types';
import { usePageTitle } from '../hooks/usePageTitle';

const POLL_MS = 5_000;

const NOTE_COLORS: Record<string, string> = {
    plan: 'blue',
    progress: 'gray',
    finding: 'green',
    question: 'purple',
    warning: 'orange',
    info: 'gray',
};

function when(ts: number): string {
    return new Date(ts * 1000).toLocaleString();
}

function ago(ts: number): string {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return `${Math.round(s)}s ago`;
    if (s < 3600) return `${Math.round(s / 60)}m ago`;
    if (s < 86400) return `${Math.round(s / 3600)}h ago`;
    return `${Math.round(s / 86400)}d ago`;
}

function jobLink(paths: BujangPaths, jrJobId: string, jobId?: unknown) {
    return paths.jobDetails(String(jobId || 0), jrJobId);
}

// one color per agent name, the same on every page
const AGENT_COLORS = ['purple', 'blue', 'teal', 'orange', 'pink', 'cyan', 'green', 'red', 'yellow'];

export const agentColor = (agent: string): string => {
    let hash = 0;
    for (const c of agent) hash = (hash * 31 + c.charCodeAt(0)) | 0;
    return `${AGENT_COLORS[Math.abs(hash) % AGENT_COLORS.length]}.500`;
};

/** Robot icon of what an agent submitted or started, colored per agent; its name and reason on hover */
export const AgentBadge: React.FC<{ tag?: AgentTag | null }> = ({ tag }) => {
    const paths = useBujangPaths();
    if (!tag) return null;
    return (
        <Tooltip content={tag.reason ? `${tag.agent}: ${tag.reason}` : tag.agent} showArrow>
            <RouterLink to={paths.agent(tag.session)} aria-label={`Started by ${tag.agent}`} onClick={(e) => e.stopPropagation()}>
                <Box as="span" display="inline-flex" verticalAlign="middle" color={agentColor(tag.agent)}>
                    <LuBot />
                </Box>
            </RouterLink>
        </Tooltip>
    );
};

/**
 * Where agents connect: `mcpUrl` of BujangProvider, else the URL the server reports, else
 * `<origin>/mcp` when this server mounts the endpoint itself. null: nothing to show (the host does
 * not serve it, or does not say where); 'off': `bujang serve --no-mcp`.
 */
function useMcpUrl(): string | 'off' | null | undefined {
    const { mcpUrl } = useBujang();
    const { data, isError } = useQuery<SettingsInfo>({
        queryKey: ['bujang-settings'],
        queryFn: getSettings,
        enabled: !mcpUrl,
        retry: false,
        staleTime: 60_000,
    });
    if (mcpUrl) return mcpUrl;
    if (isError) return null;
    if (!data) return undefined;
    const mcp = data.general.mcp;
    // mounted on this app: where the browser reached it works behind any host, port or tunnel
    if (mcp.mounted) return `${window.location.origin}${mcp.path || '/mcp'}`;
    if (mcp.url) return mcp.url;
    if (mcp.disabled) return 'off';
    return null;
}

async function copyText(text: string): Promise<boolean> {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
        // http on a non-localhost origin: no clipboard API
        const area = document.createElement('textarea');
        area.value = text;
        document.body.appendChild(area);
        area.select();
        const ok = document.execCommand('copy');
        area.remove();
        return ok;
    }
}

/** How to connect an agent to the MCP endpoint (hidden when the server does not say where it is). */
export const McpHelp: React.FC = () => {
    const url = useMcpUrl();
    const [copied, setCopied] = useState(false);
    if (url === undefined || url === null) return null;

    const box = {
        mb: 6,
        px: 4,
        py: 3,
        borderWidth: '1px',
        borderRadius: 'md',
        borderColor: 'var(--color-border)',
        bg: 'var(--color-bg-card)',
    } as const;

    if (url === 'off') {
        return (
            <Box {...box}>
                <Text fontSize="sm" color="var(--color-text-muted)">
                    MCP endpoint is off (<Code fontSize="xs">--no-mcp</Code>): agents cannot connect to this server.
                </Text>
            </Box>
        );
    }

    const command = `claude mcp add --transport http bujang ${url} --header "X-Agent-Name: my-agent"`;
    const copy = async () => {
        if (await copyText(command)) {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
        }
    };
    return (
        <Box {...box}>
            <Text fontSize="sm" fontWeight="semibold" color="var(--color-text)" mb={2}>
                Connect an agent: MCP endpoint <Code fontSize="xs">{url}</Code>
            </Text>
            <HStack gap={2} align="center">
                <Code
                    flex={1}
                    minW={0}
                    display="block"
                    whiteSpace="pre-wrap"
                    wordBreak="break-all"
                    p={2}
                    fontSize="xs"
                    bg="var(--color-bg-stripe)"
                    color="var(--color-text)"
                >
                    {command}
                </Code>
                <Tooltip content={copied ? 'Copied' : 'Copy the command'} showArrow>
                    <IconButton aria-label="Copy the command" size="sm" variant="outline" onClick={copy}>
                        {copied ? <LuCheck /> : <LuCopy />}
                    </IconButton>
                </Tooltip>
            </HStack>
            <Text fontSize="xs" mt={2} color="var(--color-text-muted)">
                The <Code fontSize="xs">X-Agent-Name</Code> header names the agent in this activity log.
            </Text>
        </Box>
    );
};

const SessionCard: React.FC<{ s: AgentSession; selected: boolean; onSelect: () => void }> = ({ s, selected, onSelect }) => (
    <Box
        as="button"
        textAlign="left"
        w="100%"
        p={3}
        borderWidth="1px"
        borderRadius="md"
        borderColor={selected ? 'var(--color-primary, #3182ce)' : 'var(--color-border)'}
        bg={selected ? 'var(--color-bg-hover)' : 'transparent'}
        onClick={onSelect}
    >
        <HStack justify="space-between">
            <Text fontWeight="semibold" color="var(--color-text)">{s.agent}</Text>
            <Text fontSize="xs" color="var(--color-text-muted)">{ago(s.last)}</Text>
        </HStack>
        <Text fontFamily="mono" fontSize="xs" color="var(--color-text-muted)">{s.session}</Text>
        <HStack gap={1} mt={1} wrap="wrap">
            <Badge size="sm">{s.calls} calls</Badge>
            {s.writes > 0 && <Badge size="sm" colorPalette="blue">{s.writes} actions</Badge>}
            {s.jobs.length > 0 && <Badge size="sm" colorPalette="purple">{s.jobs.length} jobs</Badge>}
            {s.pipelines.length > 0 && <Badge size="sm" colorPalette="purple">{s.pipelines.length} pipelines</Badge>}
            {s.errors > 0 && <Badge size="sm" colorPalette="red">{s.errors} errors</Badge>}
        </HStack>
        {s.last_note && (
            <Text fontSize="sm" mt={2} color="var(--color-text)" lineClamp={2}>{s.last_note}</Text>
        )}
    </Box>
);

const ResultLinks: React.FC<{ result?: Record<string, unknown> | null }> = ({ result }) => {
    const paths = useBujangPaths();
    if (!result) return null;
    const jr = result.jr_job_id as string | undefined;
    const run = result.run_id as string | undefined;
    // the saved pipeline it was started from, else its name (the page lists the runs of that name)
    const pipeline = (result.template ?? result.name) as string | undefined;
    return (
        <>
            {jr && (
                <Link asChild color="var(--color-link, #3182ce)" fontFamily="mono" fontSize="sm">
                    <RouterLink to={jobLink(paths, jr, result.job_id)}>{jr}{result.job_id ? ` (${String(result.job_id)})` : ''}</RouterLink>
                </Link>
            )}
            {run && (
                <Link asChild color="var(--color-link, #3182ce)" fontFamily="mono" fontSize="sm">
                    <RouterLink to={pipeline ? paths.pipelineDetails(pipeline, run) : paths.pipelines()}>pipeline {run}</RouterLink>
                </Link>
            )}
        </>
    );
};

const EventRow: React.FC<{ e: AgentEvent; showSession: boolean }> = ({ e, showSession }) => {
    const [open, setOpen] = useState(false);
    const paths = useBujangPaths();

    if (e.kind === 'note') {
        const color = NOTE_COLORS[e.level || 'info'] || 'gray';
        return (
            <Box p={3} borderLeftWidth="4px" borderLeftColor={`${color}.400`} bg="var(--color-bg-stripe)" borderRadius="sm">
                <HStack gap={2} mb={1}>
                    <Badge colorPalette={color}>{e.level || 'note'}</Badge>
                    <Text fontSize="xs" color="var(--color-text-muted)">{when(e.ts)}</Text>
                    {showSession && <Text fontSize="xs" color="var(--color-text-muted)">{e.agent}</Text>}
                </HStack>
                <Text whiteSpace="pre-wrap" color="var(--color-text)">{e.message}</Text>
                {e.jobs && e.jobs.length > 0 && (
                    <HStack gap={2} mt={1} wrap="wrap">
                        {e.jobs.map(j => (
                            <Link key={j} asChild fontFamily="mono" fontSize="sm" color="var(--color-link, #3182ce)">
                                <RouterLink to={jobLink(paths, j)}>{j}</RouterLink>
                            </Link>
                        ))}
                    </HStack>
                )}
            </Box>
        );
    }

    const hasDetail = !!(e.request && Object.keys(e.request).length) || !!e.result;
    return (
        <Box px={3} py={2} borderWidth="1px" borderColor="var(--color-border)" borderRadius="sm"
             opacity={e.write ? 1 : 0.75}>
            <HStack gap={2} wrap="wrap">
                {hasDetail ? (
                    <Button size="xs" variant="ghost" onClick={() => setOpen(!open)} px={1}>
                        {open ? <LuChevronDown /> : <LuChevronRight />}
                    </Button>
                ) : <Box w="24px" />}
                <Badge colorPalette={!e.ok ? 'red' : e.write ? 'blue' : 'gray'}>{e.tool || e.method}</Badge>
                <Text fontSize="xs" color="var(--color-text-muted)">{when(e.ts)}</Text>
                {showSession && <Text fontSize="xs" color="var(--color-text-muted)">{e.agent}</Text>}
                <Code fontSize="xs">{e.method} {e.path}</Code>
                <Text fontSize="xs" color={e.ok ? 'var(--color-text-muted)' : 'red.500'}>
                    {e.status} · {e.duration_ms} ms
                </Text>
                <ResultLinks result={e.result} />
            </HStack>
            {e.reason && (
                <Text mt={1} ml="32px" fontSize="sm" color="var(--color-text)" fontStyle="italic">“{e.reason}”</Text>
            )}
            {!e.ok && typeof e.result?.error === 'string' && (
                <Text mt={1} ml="32px" fontSize="sm" color="red.500" whiteSpace="pre-wrap">{e.result.error as string}</Text>
            )}
            {open && (
                <VStack align="stretch" mt={2} ml="32px" gap={2}>
                    {e.request && Object.entries(e.request).map(([k, v]) => (
                        <Box key={k}>
                            <Text fontSize="xs" fontWeight="semibold" color="var(--color-text-muted)">{k}</Text>
                            <Code display="block" whiteSpace="pre-wrap" p={2} fontSize="xs" maxH="400px" overflow="auto">
                                {typeof v === 'string' ? v : JSON.stringify(v, null, 2)}
                            </Code>
                        </Box>
                    ))}
                    {e.result && (
                        <Box>
                            <Text fontSize="xs" fontWeight="semibold" color="var(--color-text-muted)">result</Text>
                            <Code display="block" whiteSpace="pre-wrap" p={2} fontSize="xs">
                                {JSON.stringify(e.result, null, 2)}
                            </Code>
                        </Box>
                    )}
                </VStack>
            )}
        </Box>
    );
};

export const AgentActivityView: React.FC = () => {
    usePageTitle('Agent Activity');
    const [params, setParams] = useSearchParams();
    const session = params.get('session') || '';
    const [actionsOnly, setActionsOnly] = useState(true);

    const { data: sessions, isLoading: loadingSessions } = useQuery<AgentSession[]>({
        queryKey: ['agent-sessions'],
        queryFn: getAgentSessions,
        refetchInterval: POLL_MS,
    });

    const { data: events, isLoading: loadingEvents } = useQuery<AgentEvent[]>({
        queryKey: ['agent-activity', session, actionsOnly],
        queryFn: () => getAgentActivity({ session, writes: actionsOnly }),
        refetchInterval: POLL_MS,
    });

    // most recent first
    const timeline = useMemo(() => [...(events || [])].reverse(), [events]);

    const select = (sid: string) => {
        const next = new URLSearchParams(params);
        if (sid) next.set('session', sid); else next.delete('session');
        setParams(next);
    };

    return (
        <Box p={6}>
            <HStack mb={4} gap={3}>
                <LuBot size={24} />
                <Heading size="lg">Agent Activity</Heading>
            </HStack>
            <Text mb={6} color="var(--color-text-muted)">
                What the agents connected through the bujang MCP server are doing: their notes, the jobs
                they submitted and why, and every call they made to the API. Refreshes every 5 seconds.
            </Text>
            <McpHelp />

            <HStack align="start" gap={6}>
                <VStack w="340px" flexShrink={0} align="stretch" gap={2}>
                    <Button
                        size="sm"
                        variant={session ? 'outline' : 'solid'}
                        {...(!session
                            ? {
                                  bg: 'var(--color-primary)',
                                  color: 'var(--color-primary-text)',
                                  _hover: { bg: 'var(--color-primary-hover)' },
                              }
                            : {
                                  borderColor: 'var(--color-border)',
                                  color: 'var(--color-text)',
                              })}
                        onClick={() => select('')}
                    >
                        All sessions
                    </Button>
                    {loadingSessions && <Spinner />}
                    {sessions?.map(s => (
                        <SessionCard key={s.session} s={s} selected={s.session === session} onSelect={() => select(s.session)} />
                    ))}
                </VStack>

                <VStack flex={1} align="stretch" gap={2} minW={0}>
                    <HStack justify="space-between">
                        <Text fontWeight="semibold" color="var(--color-text)">
                            {session ? `Session ${session}` : 'All sessions'}
                        </Text>
                        <Button size="xs" variant="outline" onClick={() => setActionsOnly(!actionsOnly)}>
                            {actionsOnly ? 'Show all calls (incl. monitoring)' : 'Notes and actions only'}
                        </Button>
                    </HStack>
                    {loadingEvents && <Spinner />}
                    {timeline.length === 0 && !loadingEvents && (
                        <Text fontSize="sm" color="var(--color-text-muted)" fontStyle="italic">Nothing to show.</Text>
                    )}
                    {timeline.map(e => <EventRow key={e.id} e={e} showSession={!session} />)}
                </VStack>
            </HStack>
        </Box>
    );
};

export default AgentActivityView;
