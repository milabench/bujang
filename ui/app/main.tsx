// Minimal standalone app around @milabench/bujang, served by the default bujang server.
import React from 'react';
import ReactDOM from 'react-dom/client';
import { ChakraProvider, createSystem, defaultConfig, Box, Flex, HStack, Link, Text } from '@chakra-ui/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter, Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { BujangProvider, bujangNavItems, bujangRouteElements, createBujangPaths } from '../src';
import '../src/theme.css';

const system = createSystem(defaultConfig);
const queryClient = new QueryClient();
const paths = createBujangPaths();

function Nav() {
    return (
        <Flex as="nav" px={6} py={3} gap={6} align="center" borderBottomWidth="1px" borderColor="var(--color-border)" bg="var(--color-bg-card)">
            <Text fontWeight="bold" color="var(--color-text)">bujang</Text>
            <HStack gap={4} wrap="wrap">
                {bujangNavItems(paths).map((item) => (
                    <Link key={item.view} asChild color="var(--color-text)">
                        <NavLink to={item.path} end>{item.label}</NavLink>
                    </Link>
                ))}
            </HStack>
        </Flex>
    );
}

function App() {
    return (
        <QueryClientProvider client={queryClient}>
            <ChakraProvider value={system}>
                <BrowserRouter>
                    <BujangProvider>
                        <Box minH="100vh" bg="var(--color-bg-page)">
                            <Nav />
                            <Routes>
                                <Route path="/" element={<Navigate to={paths.jobs()} replace />} />
                                {bujangRouteElements()}
                            </Routes>
                        </Box>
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
