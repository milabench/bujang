/**
 * Run-time UI extensions: the modules the server lists (GET /ui/extensions, the `ui_extension` of its Python
 * plugins), imported when the app starts. They do not bundle React, Chakra, react-query, react-router or
 * bujang: `bujangExtensionVite()` (`@milabench/bujang/vite`) makes their imports of those read the copies of
 * the app, put on `globalThis.__BUJANG_SHARED__` here, so hooks, contexts and the theme are the app's.
 */
import * as React from 'react';
import * as ReactDOM from 'react-dom';
import * as JsxRuntime from 'react/jsx-runtime';
import * as Chakra from '@chakra-ui/react';
import * as ReactQuery from '@tanstack/react-query';
import * as ReactRouter from 'react-router-dom';
import * as Bujang from '../index';
import { configureBujangApi, getUiExtensions, uiExtensionUrl } from '../api';
import type { BujangHttpClient } from '../api';
import type { BujangExtension } from '../extensions';

export const SHARED_GLOBAL = '__BUJANG_SHARED__';

/** The modules an extension gets from the app (keep in sync with SHARED_MODULES of vite/index.js) */
export const SHARED_MODULES = [
    'react',
    'react-dom',
    'react/jsx-runtime',
    '@chakra-ui/react',
    '@tanstack/react-query',
    'react-router-dom',
    '@milabench/bujang',
] as const;

/** A namespace with a `default` (what `import X from 'm'` reads) */
const withDefault = (ns: object) => ({ ...ns, default: (ns as { default?: unknown }).default ?? ns });

/** Put the app's modules where the extensions read them */
export function shareModules(): void {
    const g = globalThis as Record<string, unknown>;
    if (g[SHARED_GLOBAL]) return;
    const modules: Record<(typeof SHARED_MODULES)[number], object> = {
        react: React,
        'react-dom': ReactDOM,
        'react/jsx-runtime': JsxRuntime,
        '@chakra-ui/react': Chakra,
        '@tanstack/react-query': ReactQuery,
        'react-router-dom': ReactRouter,
        '@milabench/bujang': Bujang,
    };
    g[SHARED_GLOBAL] = Object.fromEntries(Object.entries(modules).map(([name, ns]) => [name, withDefault(ns)]));
}

const isExtension = (value: unknown): value is BujangExtension =>
    !!value && typeof value === 'object' && typeof (value as BujangExtension).name === 'string';

/** Import one extension module: its default export (an extension, or a function returning one) */
export async function importExtension(url: string): Promise<BujangExtension> {
    shareModules();
    const mod = await import(/* @vite-ignore */ url);
    let ext: unknown = mod.default ?? mod.extension;
    if (typeof ext === 'function') ext = await (ext as () => unknown)();
    if (!isExtension(ext)) throw new Error('its default export is not a bujang extension (defineBujangExtension)');
    return ext;
}

/** The extensions of the server; one that fails is left out with a warning, no server list: none */
export async function loadServerExtensions(apiBase?: string, axios?: BujangHttpClient): Promise<BujangExtension[]> {
    configureBujangApi({ apiBase, axios });
    let listed: Awaited<ReturnType<typeof getUiExtensions>>;
    try {
        listed = await getUiExtensions();
    } catch (error) {
        console.warn('bujang: no UI extension list from the server:', (error as { message?: string }).message);
        return [];
    }
    const loaded = await Promise.all(listed.map(async (info): Promise<BujangExtension | null> => {
        try {
            const ext = await importExtension(uiExtensionUrl(info.url));
            return { ...ext, version: ext.version ?? info.version ?? undefined };
        } catch (error) {
            console.warn(`bujang: UI extension ${info.name} failed to load:`, error);
            return null;
        }
    }));
    return loaded.filter((e): e is BujangExtension => e !== null);
}
