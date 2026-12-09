import React, { createContext, useContext, useEffect, useMemo } from 'react';
import { configureBujangApi, DEFAULT_API_BASE } from './api';
import type { BujangHttpClient } from './api';
import { createBujangPaths } from './paths';
import type { BujangPaths } from './paths';
import { setBujangToastHandler } from './toast';
import type { BujangToastHandler } from './toast';
import { BujangToaster } from './components/toaster';
import { BujangExtensionsProvider } from './extensions';
import type { BujangExtension } from './extensions';

export interface BujangProviderProps {
    /** Prefix of the bujang HTTP routes. Default "/api/slurm". */
    apiBase?: string;
    /** Axios instance used for every request. apiBase is joined to its baseURL. */
    axios?: BujangHttpClient;
    /** Where the host mounted the views (same value as `bujangRoutes({ basePath })`). Default "". */
    basePath?: string;
    /** Override some or all URL builders (defaults derive from basePath). */
    paths?: Partial<BujangPaths>;
    /** Toast handler. When omitted bujang renders its own Chakra toaster. */
    toast?: BujangToastHandler;
    /** Page title hook, called by every view with its title. Default sets document.title. */
    usePageTitle?: (title: string) => void;
    /** Suffix of the default document.title ("<title> - <suffix>"). Default "bujang". */
    titleSuffix?: string;
    /** Force the Monaco editor theme. Default follows the `dark` class / data-theme on <html>. */
    colorMode?: 'light' | 'dark';
    /**
     * URL of the MCP endpoint shown on the Agent Activity page (e.g. when the host serves it on
     * its own port). Default: what the server reports, else `<origin>/mcp` when it mounts it.
     */
    mcpUrl?: string;
    /** UI extensions: Overview blocks, pages, job tabs, cards, theme (see defineBujangExtension) */
    extensions?: BujangExtension[];
    children?: React.ReactNode;
}

export interface BujangContextValue {
    apiBase: string;
    paths: BujangPaths;
    usePageTitle?: (title: string) => void;
    titleSuffix: string;
    colorMode?: 'light' | 'dark';
    mcpUrl?: string;
}

const defaultContext: BujangContextValue = {
    apiBase: DEFAULT_API_BASE,
    paths: createBujangPaths(),
    titleSuffix: 'bujang',
};

const BujangContext = createContext<BujangContextValue>(defaultContext);

export function BujangProvider({
    apiBase = DEFAULT_API_BASE,
    axios,
    basePath = '',
    paths,
    toast,
    usePageTitle,
    titleSuffix = 'bujang',
    colorMode,
    mcpUrl,
    extensions,
    children,
}: BujangProviderProps): React.ReactElement {
    // Configure synchronously so the children's first queries use it.
    configureBujangApi({ apiBase, axios });
    setBujangToastHandler(toast);

    useEffect(() => {
        configureBujangApi({ apiBase, axios });
        setBujangToastHandler(toast);
        return () => {
            configureBujangApi();
            setBujangToastHandler(undefined);
        };
    }, [apiBase, axios, toast]);

    const value = useMemo<BujangContextValue>(() => ({
        apiBase,
        paths: { ...createBujangPaths(basePath), ...paths },
        usePageTitle,
        titleSuffix,
        colorMode,
        mcpUrl,
    }), [apiBase, basePath, paths, usePageTitle, titleSuffix, colorMode, mcpUrl]);

    return (
        <BujangContext.Provider value={value}>
            {!toast && <BujangToaster />}
            <BujangExtensionsProvider extensions={extensions}>{children}</BujangExtensionsProvider>
        </BujangContext.Provider>
    );
}

export function useBujang(): BujangContextValue {
    return useContext(BujangContext);
}

export function useBujangPaths(): BujangPaths {
    return useContext(BujangContext).paths;
}
