/**
 * The standalone bujang app (what `bujang serve` shows): side panel, colour mode, update button, routes.
 * Exported so a user's own package can render it with its extensions:
 *
 *     import '@milabench/bujang/theme.css';
 *     import { BujangApp } from '@milabench/bujang';
 *     createRoot(el).render(<BujangApp extensions={[mylab]} />);
 */
import React, { useEffect, useMemo, useState } from 'react';
import { ChakraProvider, createSystem, defaultConfig, Box, Button, Drawer, Flex, HStack, IconButton, Portal, Spinner, Text, VStack } from '@chakra-ui/react';
import { LuBookOpen, LuBug, LuCircleArrowUp, LuMenu, LuMoon, LuPanelLeftClose, LuPanelLeftOpen, LuSun } from 'react-icons/lu';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom';
import { BujangDashboardsNav } from '../components/DashboardsNav';
import { BujangOrganizerNav } from '../components/OrganizerNav';
import { BujangProjectsNav } from '../components/ProjectsNav';
import { Tooltip } from '../components/tooltip';
import { BujangProvider } from '../context';
import type { BujangProviderProps } from '../context';
import { bujangNavItems, createBujangPaths } from '../paths';
import { bujangRouteElements } from '../routes';
import { getSettings, getUpdateCheck, installUpdate } from '../api';
import type { SettingsInfo, UpdateCheck } from '../types';
import { toaster } from '../toast';
import { extensionNavItems, extensionRouteElements, useBujangExtensions } from '../extensions';
import type { BujangExtension } from '../extensions';
import { loadServerExtensions } from './runtime';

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

const DOCS_URL = 'https://bujang.readthedocs.io';

/** Opens the bujang documentation in a new tab */
function DocsButton() {
    const label = 'Documentation';
    return (
        <IconButton asChild aria-label={label} title={label} size="sm" variant="ghost" color="var(--color-text)">
            <a href={DOCS_URL} target="_blank" rel="noopener noreferrer">
                <LuBookOpen />
            </a>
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
    const extensions = useBujangExtensions();
    const items = [...bujangNavItems(paths), ...extensionNavItems(extensions)];
    return (
        <VStack as="ul" align="stretch" gap={1} listStyleType="none" m={0} p={0}>
            {items.map((item) => {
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
    const { brand } = useBujangExtensions();
    const toggleLabel = collapsed ? 'Expand the side panel' : 'Collapse the side panel';
    return (
        <Flex direction="column" h="100%" py={3} px={collapsed ? 2 : 3} gap={4}>
            <HStack justify={collapsed ? 'center' : 'space-between'} px={collapsed ? 0 : 1} minH="32px">
                {!collapsed && (
                    <HStack gap={2} align="baseline" minW={0}>
                        <BrandLogo logo={brand.logo} />
                        <Text fontWeight="bold" fontSize="lg" color="var(--color-text)" truncate>{brand.name ?? 'bujang'}</Text>
                        {version && <Text fontSize="xs" color="var(--color-text-muted)" title="bujang version">v{version}</Text>}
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
                    <BujangDashboardsNav collapsed={collapsed} onNavigate={onNavigate} />
                    {/* only shown when there are some */}
                    <BujangOrganizerNav organizer="experiments" collapsed={collapsed} onNavigate={onNavigate} />
                    <BujangOrganizerNav organizer="groups" collapsed={collapsed} onNavigate={onNavigate} />
                </VStack>
            </Box>
            <Flex direction={collapsed ? 'column' : 'row'} align="center" justify={collapsed ? 'center' : 'flex-start'} gap={1}>
                <ColorModeToggle />
                <ReportIssueButton />
                <DocsButton />
            </Flex>
        </Flex>
    );
}

function BrandLogo({ logo }: { logo?: string | React.ReactNode }) {
    if (!logo) return null;
    if (typeof logo === 'string') return <img src={logo} alt="" style={{ height: 20, alignSelf: 'center' }} />;
    return <>{logo}</>;
}

function Layout({ children }: { children: React.ReactNode }) {
    const { brand } = useBujangExtensions();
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
                <Text fontWeight="bold" color="var(--color-text)">{brand.name ?? 'bujang'}</Text>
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

export interface BujangAppProps extends Omit<BujangProviderProps, 'children' | 'extensions' | 'basePath'> {
    /** extensions built into the app (defineBujangExtension) */
    extensions?: BujangExtension[];
    /**
     * also load the extensions the server lists (the `ui_extension` of its Python plugins, GET /ui/extensions).
     * Default true.
     */
    serverExtensions?: boolean;
    /** Chakra system configs merged after the extensions' `theme.chakra` (createSystem(defaultConfig, ...)) */
    chakra?: Record<string, unknown>[];
    /** a query client of the host; default: a new one */
    queryClient?: QueryClient;
    /** where `/` goes; default the jobs page */
    home?: string;
}

/** The app, its extensions loaded first (a failing one is left out with a warning) */
export function BujangApp({ extensions = [], serverExtensions = true, chakra = [], queryClient, home, ...provider }: BujangAppProps) {
    const client = useMemo(() => queryClient ?? new QueryClient(), [queryClient]);
    const [loaded, setLoaded] = useState<BujangExtension[] | null>(serverExtensions ? null : []);

    useEffect(() => {
        if (!serverExtensions) return;
        let alive = true;
        loadServerExtensions(provider.apiBase, provider.axios).then((found) => alive && setLoaded(found));
        return () => { alive = false; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [serverExtensions, provider.apiBase]);

    const all = useMemo(() => [...(loaded ?? []), ...extensions], [loaded, extensions]);
    const system = useMemo(() => {
        const configs = [...all.map((e) => e.theme?.chakra).filter(Boolean), ...chakra] as Parameters<typeof createSystem>[1][];
        return createSystem(defaultConfig, ...configs);
    }, [all, chakra]);
    const titleSuffix = provider.titleSuffix ?? all.reduce<string | undefined>((s, e) => e.theme?.brand?.titleSuffix ?? e.theme?.brand?.name ?? s, undefined);

    if (loaded === null) {
        // Chakra components need the provider, the spinner too (else the app does not mount)
        return (
            <ChakraProvider value={system}>
                <Flex h="100vh" align="center" justify="center"><Spinner /></Flex>
            </ChakraProvider>
        );
    }
    return (
        <QueryClientProvider client={client}>
            <ChakraProvider value={system}>
                <BrowserRouter>
                    <BujangProvider {...provider} titleSuffix={titleSuffix} extensions={all}>
                        <AppRoutes home={home} />
                    </BujangProvider>
                </BrowserRouter>
            </ChakraProvider>
        </QueryClientProvider>
    );
}

function AppRoutes({ home }: { home?: string }) {
    const extensions = useBujangExtensions();
    return (
        <Layout>
            <Routes>
                <Route path="/" element={<Navigate to={home ?? paths.jobs()} replace />} />
                {bujangRouteElements({ projects: true, organizers: true })}
                {extensionRouteElements(extensions)}
            </Routes>
        </Layout>
    );
}
