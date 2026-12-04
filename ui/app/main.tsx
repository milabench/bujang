// Minimal standalone app around @milabench/bujang, served by the default bujang server.
import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';
import { ChakraProvider, createSystem, defaultConfig, Box, Button, Drawer, Flex, HStack, IconButton, Portal, Spinner, Text, VStack } from '@chakra-ui/react';
import { LuBug, LuCircleArrowUp, LuMenu, LuMoon, LuPanelLeftClose, LuPanelLeftOpen, LuSun } from 'react-icons/lu';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom';
import { BujangOrganizerNav, BujangProjectsNav, BujangProvider, Tooltip, bujangNavItems, bujangRouteElements, createBujangPaths, getSettings, getUpdateCheck, installUpdate } from '../src';
import type { SettingsInfo, UpdateCheck } from '../src';
import { toaster } from '../src/toast';
import '../src/theme.css';

const system = createSystem(defaultConfig);
const queryClient = new QueryClient();
const paths = createBujangPaths();

type ColorMode = 'light' | 'dark';
const COLOR_MODE_KEY = 'bujang-color-mode';

function initialColorMode(): ColorMode {
    // index.html already put the saved / system mode on <html> before the first paint
    return document.documentElement.classList.contains('dark') ? 'dark' : 'light';
}

/** Light / dark switch: the `dark` class on <html> drives Chakra, theme.css and the Monaco editor. */
function ColorModeToggle() {
    const [mode, setMode] = useState<ColorMode>(initialColorMode);

    useEffect(() => {
        const root = document.documentElement;
        root.classList.remove('light', 'dark');
        root.classList.add(mode);
        root.style.colorScheme = mode;
    }, [mode]);

    const toggle = () => {
        const next: ColorMode = mode === 'dark' ? 'light' : 'dark';
        try {
            localStorage.setItem(COLOR_MODE_KEY, next);
        } catch {
            // private mode: the choice lasts for this page only
        }
        setMode(next);
    };

    const label = mode === 'dark' ? 'Switch to light mode' : 'Switch to dark mode';
    return (
        <IconButton aria-label={label} title={label} size="sm" variant="ghost" color="var(--color-text)" onClick={toggle}>
            {mode === 'dark' ? <LuSun /> : <LuMoon />}
        </IconButton>
    );
}

const ISSUES_URL = 'https://github.com/milabench/bujang/issues/new';

/** Opens a new GitHub issue on the bujang repository, prefilled with the version, the page and the browser */
function ReportIssueButton() {
    const version = useVersion();
    const location = useLocation();
    const open = () => {
        const body = [
            '### What happened',
            '',
            '',
            '### What did you expect',
            '',
            '',
            '### Environment',
            `* bujang: ${version ? `v${version}` : 'unknown'}`,
            `* page: \`${location.pathname}${location.search}\``,
            `* browser: ${navigator.userAgent}`,
        ].join('\n');
        const url = `${ISSUES_URL}?${new URLSearchParams({ body }).toString()}`;
        window.open(url, '_blank', 'noopener,noreferrer');
    };
    const label = 'Report an issue on GitHub';
    return (
        <IconButton aria-label={label} title={label} size="sm" variant="ghost" color="var(--color-text)" onClick={open}>
            <LuBug />
        </IconButton>
    );
}

const COLLAPSED_KEY = 'bujang-nav-collapsed';
const PANEL_WIDTH = '220px';
const PANEL_COLLAPSED = '60px';

function readCollapsed(): boolean {
    try {
        return localStorage.getItem(COLLAPSED_KEY) === '1';
    } catch {
        return false;
    }
}

/** The version from the settings route (shared with the Settings page query), omitted until loaded */
function useVersion(): string | undefined {
    const { data } = useQuery<SettingsInfo>({
        queryKey: ['bujang-settings'],
        queryFn: getSettings,
        staleTime: 60_000,
        retry: false,
    });
    return data?.general.version;
}

const HOUR = 3_600_000;

/** Wait for the restarted server to answer with `version`, then reload the page (false after ~2 min) */
async function waitForVersion(version: string): Promise<boolean> {
    for (let i = 0; i < 60; i++) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        try {
            const settings = await getSettings();
            if (settings.general.version === version) return true;
        } catch {
            // the server is restarting
        }
    }
    return false;
}

/**
 * Shown when PyPI has a newer bujang (the server asks PyPI once a day). On a server that can update
 * itself: upgrade, restart, reload the page. Otherwise: the version and how to upgrade, in a tooltip.
 */
function UpdateButton({ collapsed }: { collapsed: boolean }) {
    const { data } = useQuery<UpdateCheck>({
        queryKey: ['bujang-update'],
        queryFn: () => getUpdateCheck(),
        staleTime: HOUR,
        refetchInterval: HOUR,
        retry: false,
    });
    const [phase, setPhase] = useState<'idle' | 'updating' | 'restarting'>('idle');

    if (!data?.update_available || !data.latest) return null;
    const latest = data.latest;

    const command = data.install.command?.join(' ');
    const help = data.can_update
        ? `Update bujang ${data.current} → ${latest} and restart the server`
        : `bujang ${latest} is available. ${data.reason ?? ''}${command ? ` (${command})` : ''}`;

    const update = async () => {
        if (!data.can_update || phase !== 'idle') return;
        const ok = window.confirm(
            `Update bujang ${data.current} → ${latest}?\n\nRuns: ${command}\n\n`
            + 'The server restarts afterwards (jobs on the clusters keep running).',
        );
        if (!ok) return;
        setPhase('updating');
        try {
            const result = await installUpdate();
            if (!result.success) {
                toaster.create({ type: 'error', title: 'Update failed', description: result.output.slice(-500), duration: 15000, closable: true });
                setPhase('idle');
                return;
            }
            if (!result.restarting || !result.installed) {
                toaster.create({
                    type: 'info',
                    title: result.installed === result.previous ? 'Already up to date on disk' : 'Updated',
                    description: 'Restart bujang serve to use the new version.',
                    closable: true,
                });
                setPhase('idle');
                return;
            }
            setPhase('restarting');
            if (await waitForVersion(result.installed)) {
                window.location.reload();
            } else {
                toaster.create({ type: 'warning', title: 'The server did not come back', description: 'Start bujang serve again.', closable: true });
                setPhase('idle');
            }
        } catch (error) {
            toaster.create({ type: 'error', title: 'Update failed', description: (error as { message?: string }).message, closable: true });
            setPhase('idle');
        }
    };

    const busy = phase !== 'idle';
    const label = phase === 'updating' ? 'Updating…' : phase === 'restarting' ? 'Restarting…' : `Update to v${latest}`;
    return (
        <Tooltip content={busy ? label : help} positioning={{ placement: 'right' }} showArrow>
            {collapsed ? (
                <IconButton aria-label={help} size="sm" variant="ghost" color="var(--color-primary)" onClick={update} disabled={busy}>
                    {busy ? <Spinner size="sm" /> : <LuCircleArrowUp />}
                </IconButton>
            ) : (
                <Button
                    size="xs"
                    variant="outline"
                    color="var(--color-primary)"
                    borderColor="var(--color-border)"
                    onClick={update}
                    disabled={busy}
                    cursor={data.can_update ? 'pointer' : 'help'}
                >
                    {busy ? <Spinner size="xs" /> : <LuCircleArrowUp />}
                    {data.can_update || busy ? label : `v${latest} available`}
                </Button>
            )}
        </Tooltip>
    );
}

function NavItems({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
    return (
        <VStack as="ul" align="stretch" gap={1} listStyleType="none" m={0} p={0}>
            {bujangNavItems(paths).map((item) => {
                const Icon = item.icon;
                return (
                    <li key={item.view}>
                        <Tooltip content={item.label} positioning={{ placement: 'right' }} disabled={!collapsed} showArrow>
                            <NavLink to={item.path} end onClick={onNavigate} aria-label={collapsed ? item.label : undefined}>
                                {({ isActive }) => (
                                    <HStack
                                        gap={3}
                                        px={collapsed ? 0 : 3}
                                        py={2}
                                        justify={collapsed ? 'center' : 'flex-start'}
                                        borderRadius="md"
                                        fontSize="sm"
                                        fontWeight={isActive ? 'semibold' : 'normal'}
                                        color={isActive ? 'var(--color-primary)' : 'var(--color-text)'}
                                        bg={isActive ? 'var(--color-bg-hover)' : 'transparent'}
                                        _hover={{ bg: 'var(--color-bg-hover)' }}
                                    >
                                        {Icon && <Icon size={18} />}
                                        {!collapsed && <Text as="span" truncate>{item.label}</Text>}
                                    </HStack>
                                )}
                            </NavLink>
                        </Tooltip>
                    </li>
                );
            })}
        </VStack>
    );
}

/** Side panel: name and version, the views, the colour mode toggle at the bottom */
function Panel({ collapsed, onToggle, onNavigate }: { collapsed: boolean; onToggle?: () => void; onNavigate?: () => void }) {
    const version = useVersion();
    const toggleLabel = collapsed ? 'Expand the side panel' : 'Collapse the side panel';
    return (
        <Flex direction="column" h="100%" py={3} px={collapsed ? 2 : 3} gap={4}>
            <HStack justify={collapsed ? 'center' : 'space-between'} px={collapsed ? 0 : 1} minH="32px">
                {!collapsed && (
                    <HStack gap={2} align="baseline" minW={0}>
                        <Text fontWeight="bold" fontSize="lg" color="var(--color-text)">bujang</Text>
                        {version && <Text fontSize="xs" color="var(--color-text-muted)">v{version}</Text>}
                    </HStack>
                )}
                {onToggle && (
                    <IconButton aria-label={toggleLabel} title={toggleLabel} size="sm" variant="ghost" color="var(--color-text)" onClick={onToggle}>
                        {collapsed ? <LuPanelLeftOpen /> : <LuPanelLeftClose />}
                    </IconButton>
                )}
            </HStack>
            <HStack justify={collapsed ? 'center' : 'flex-start'} px={collapsed ? 0 : 1} mt={-2} _empty={{ display: 'none' }}>
                <UpdateButton collapsed={collapsed} />
            </HStack>
            <Box as="nav" flex={1} overflowY="auto">
                <NavItems collapsed={collapsed} onNavigate={onNavigate} />
                <VStack align="stretch" gap={4} mt={4}>
                    <BujangProjectsNav collapsed={collapsed} onNavigate={onNavigate} />
                    {/* only shown when there are some */}
                    <BujangOrganizerNav organizer="experiments" collapsed={collapsed} onNavigate={onNavigate} />
                    <BujangOrganizerNav organizer="groups" collapsed={collapsed} onNavigate={onNavigate} />
                </VStack>
            </Box>
            <Flex direction={collapsed ? 'column' : 'row'} align="center" justify={collapsed ? 'center' : 'flex-start'} gap={1}>
                <ColorModeToggle />
                <ReportIssueButton />
            </Flex>
        </Flex>
    );
}

function Layout({ children }: { children: React.ReactNode }) {
    const [collapsed, setCollapsed] = useState(readCollapsed);
    const [drawerOpen, setDrawerOpen] = useState(false);
    const location = useLocation();
    useEffect(() => setDrawerOpen(false), [location.pathname]);

    const toggle = () => {
        const next = !collapsed;
        try {
            localStorage.setItem(COLLAPSED_KEY, next ? '1' : '0');
        } catch {
            // private mode: the choice lasts for this page only
        }
        setCollapsed(next);
    };

    return (
        <Flex h="100vh" bg="var(--color-bg-page)" direction={{ base: 'column', md: 'row' }}>
            {/* wide screens: the side panel */}
            <Box
                as="aside"
                display={{ base: 'none', md: 'block' }}
                w={collapsed ? PANEL_COLLAPSED : PANEL_WIDTH}
                flexShrink={0}
                h="100vh"
                borderRightWidth="1px"
                borderColor="var(--color-border)"
                bg="var(--color-bg-card)"
                transition="width 0.15s ease"
            >
                <Panel collapsed={collapsed} onToggle={toggle} />
            </Box>

            {/* narrow screens: a top bar and a drawer */}
            <HStack
                display={{ base: 'flex', md: 'none' }}
                px={3}
                py={2}
                gap={2}
                flexShrink={0}
                borderBottomWidth="1px"
                borderColor="var(--color-border)"
                bg="var(--color-bg-card)"
            >
                <IconButton aria-label="Open the menu" size="sm" variant="ghost" color="var(--color-text)" onClick={() => setDrawerOpen(true)}>
                    <LuMenu />
                </IconButton>
                <Text fontWeight="bold" color="var(--color-text)">bujang</Text>
            </HStack>
            <Drawer.Root open={drawerOpen} onOpenChange={(e) => setDrawerOpen(e.open)} placement="start">
                <Portal>
                    <Drawer.Backdrop />
                    <Drawer.Positioner>
                        <Drawer.Content maxW={PANEL_WIDTH} bg="var(--color-bg-card)" borderRightWidth="1px" borderColor="var(--color-border)">
                            <Drawer.Body p={0}>
                                <Panel collapsed={false} onNavigate={() => setDrawerOpen(false)} />
                            </Drawer.Body>
                        </Drawer.Content>
                    </Drawer.Positioner>
                </Portal>
            </Drawer.Root>

            {/* the content scrolls on its own */}
            <Box as="main" flex={1} minW={0} minH={0} overflow="auto">
                {children}
            </Box>
        </Flex>
    );
}

function App() {
    return (
        <QueryClientProvider client={queryClient}>
            <ChakraProvider value={system}>
                <BrowserRouter>
                    <BujangProvider>
                        <Layout>
                            <Routes>
                                <Route path="/" element={<Navigate to={paths.jobs()} replace />} />
                                {bujangRouteElements({ projects: true, organizers: true })}
                            </Routes>
                        </Layout>
                    </BujangProvider>
                </BrowserRouter>
            </ChakraProvider>
        </QueryClientProvider>
    );
}

ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
        <App />
    </React.StrictMode>,
);
