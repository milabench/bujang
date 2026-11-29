import React, { createContext, useContext, useEffect, useMemo } from 'react';
import { configureBujangApi, DEFAULT_API_BASE } from './api';
import type { BujangHttpClient } from './api';
import { createBujangPaths } from './paths';
import type { BujangPaths } from './paths';
import { setBujangToastHandler } from './toast';
import type { BujangToastHandler } from './toast';
import { BujangToaster } from './components/toaster';

/** Result of the optional host "push job data" action shown on the job logs page. */
export interface PushJobDataResult {
    status: string;
    [key: string]: unknown;
}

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
     * Optional host action rendered as a "Push Data" button on the job logs page
     * (e.g. to push job results to a database).
     */
    pushJobData?: (jrJobId: string) => Promise<PushJobDataResult>;
    /**
     * URL of the MCP endpoint shown on the Agent Activity page (e.g. when the host serves it on
     * its own port). Default: what the server reports, else `<origin>/mcp` when it mounts it.
     */
    mcpUrl?: string;
    children?: React.ReactNode;
}

export interface BujangContextValue {
    apiBase: string;
    paths: BujangPaths;
    usePageTitle?: (title: string) => void;
    titleSuffix: string;
    colorMode?: 'light' | 'dark';
    pushJobData?: (jrJobId: string) => Promise<PushJobDataResult>;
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
    pushJobData,
    mcpUrl,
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
        pushJobData,
        mcpUrl,
    }), [apiBase, basePath, paths, usePageTitle, titleSuffix, colorMode, pushJobData, mcpUrl]);

    return (
        <BujangContext.Provider value={value}>
            {!toast && <BujangToaster />}
            {children}
        </BujangContext.Provider>
    );
}

export function useBujang(): BujangContextValue {
    return useContext(BujangContext);
}

export function useBujangPaths(): BujangPaths {
    return useContext(BujangContext).paths;
}
