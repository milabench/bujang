// Minimal standalone app around @milabench/bujang, served by the default bujang server.
import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';
import { ChakraProvider, createSystem, defaultConfig, Box, Drawer, Flex, HStack, IconButton, Portal, Text, VStack } from '@chakra-ui/react';
import { LuMenu, LuMoon, LuPanelLeftClose, LuPanelLeftOpen, LuSun } from 'react-icons/lu';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom';
import { BujangProvider, Tooltip, bujangNavItems, bujangRouteElements, createBujangPaths, getSettings } from '../src';
import type { SettingsInfo } from '../src';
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
            <Box as="nav" flex={1} overflowY="auto">
                <NavItems collapsed={collapsed} onNavigate={onNavigate} />
            </Box>
            <HStack justify={collapsed ? 'center' : 'flex-start'}>
                <ColorModeToggle />
            </HStack>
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
                                {bujangRouteElements()}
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
