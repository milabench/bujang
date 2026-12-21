/**
 * UI extensions: what a user's own package adds to the bujang pages, without forking bujang.
 *
 *     import { defineBujangExtension } from '@milabench/bujang';
 *
 *     export default defineBujangExtension({
 *         name: 'mylab',
 *         blocks: [{ kind: 'gpu-timeline', label: 'GPU timeline', render: GpuTimeline }],
 *         pages: [{ id: 'reports', path: '/reports', element: <Reports />, nav: { label: 'Reports', icon: LuFileText } }],
 *         jobTabs: [{ id: 'profile', label: 'Profile', render: ProfileTab }],
 *         cards: [{ id: 'quota', slot: 'submit.left', render: QuotaCard }],
 *         theme: { brand: { name: 'MyLab' }, colors: { light: { '--color-primary': '#7c3aed' } } },
 *     });
 *
 * Two ways in, the same object:
 * - build time: the user's app renders `<BujangApp extensions={[mylab]} />` (or `<BujangProvider extensions>`)
 * - run time: a Python plugin sets `ui_extension` to the built module (see `bujangExtensionVite` in
 *   `@milabench/bujang/vite`); the stock `bujang serve` UI imports it at start up
 *
 * A block kind that is not built in must also be declared by a Python plugin (`Plugin.overview_blocks()`),
 * otherwise the server refuses the layouts that use it.
 */
import React, { createContext, useContext, useMemo } from 'react';
import { Route } from 'react-router-dom';
import type { IconType } from 'react-icons';
import { normalizeBasePath } from './paths';
import type { JobData } from './types';

/** A block of an Overview layout added by an extension: its `kind` and any JSON fields */
export interface ExtensionBlock {
    kind: string;
    title?: string;
    [field: string]: unknown;
}

export interface BujangBlockProps<B extends ExtensionBlock = ExtensionBlock> {
    /** the bujang job id (jr job id); NO_JOB_ID on a collection Overview */
    jobId: string;
    /** the data files of the job: path, rank, events and their fields */
    files: JobData['files'];
    block: B;
    /** the layout is being edited */
    editing: boolean;
    /** replace the block in the layout (saved with the layout) */
    onChange: (block: B) => void;
}

export interface BujangBlockDefinition<B extends ExtensionBlock = ExtensionBlock> {
    /** the `kind` of the blocks it draws; a built-in kind cannot be replaced */
    kind: string;
    /** its name in the "Add" buttons and its badge */
    label: string;
    /** the block added by the "Add" button; default `{ kind, title: label }` */
    create?: (files: JobData['files']) => B;
    render: React.ComponentType<BujangBlockProps<B>>;
    /** settings of the block, opened with its gear button */
    editor?: React.ComponentType<BujangBlockProps<B> & { onClose: () => void }>;
}

export interface BujangPageDefinition {
    /** unique among the pages (the route key) */
    id: string;
    /** react-router pattern relative to the base path, e.g. "/reports" or "/reports/:name" */
    path: string;
    element: React.ReactNode;
    /** an entry in the side panel, after the built-in ones */
    nav?: { label: string; icon?: IconType; order?: number; to?: string };
}

export interface BujangJobTabProps {
    jobId: string;
    slurmJobId?: string;
    /** the job's Slurm state when known (RUNNING, COMPLETED, ...) */
    status?: string | null;
}

export interface BujangJobTabDefinition {
    /** its value in the URL: ?tab=<id> */
    id: string;
    label: string;
    render: React.ComponentType<BujangJobTabProps>;
    order?: number;
}

/** Where a card can go */
export type BujangCardSlot =
    /** above the jobs table */
    | 'jobs.top'
    /** the job page, under its header */
    | 'job.top'
    /** the submit page, left column (after the job environment) */
    | 'submit.left'
    /** the submit page, right column (above the template) */
    | 'submit.right';

export interface BujangCardProps {
    slot: BujangCardSlot;
    /** job page: the job; submit page: the picked cluster */
    jobId?: string;
    slurmJobId?: string;
    cluster?: string;
}

export interface BujangCardDefinition {
    id: string;
    slot: BujangCardSlot;
    render: React.ComponentType<BujangCardProps>;
    order?: number;
}

export interface BujangTheme {
    /** name, logo (image URL or element) and the suffix of the page titles */
    brand?: { name?: string; logo?: string | React.ReactNode; titleSuffix?: string };
    /** values of the --color-* variables of theme.css (or any CSS variable), per colour mode */
    colors?: { light?: Record<string, string>; dark?: Record<string, string> };
    /** more CSS, added after the colours */
    css?: string;
    /** merged into the Chakra system by BujangApp (createSystem(defaultConfig, ...configs)) */
    chakra?: Record<string, unknown>;
}

export interface BujangExtension {
    name: string;
    version?: string;
    blocks?: BujangBlockDefinition<any>[]; // eslint-disable-line @typescript-eslint/no-explicit-any
    pages?: BujangPageDefinition[];
    jobTabs?: BujangJobTabDefinition[];
    cards?: BujangCardDefinition[];
    theme?: BujangTheme;
}

/** Identity: types the extension object */
export function defineBujangExtension<E extends BujangExtension>(extension: E): E {
    return extension;
}

export const BUILTIN_BLOCK_KINDS = ['logs', 'chart', 'artifacts', 'files', 'stats', 'compare', 'preview-row', 'preview', 'preview-compare', 'section', 'health', 'text', 'columns'] as const;

/** Everything the extensions add, merged: later extensions win on a duplicate id / kind / brand field */
export interface BujangExtensions {
    list: BujangExtension[];
    blocks: Map<string, BujangBlockDefinition>;
    pages: BujangPageDefinition[];
    jobTabs: BujangJobTabDefinition[];
    cards: BujangCardDefinition[];
    brand: NonNullable<BujangTheme['brand']>;
}

const byOrder = <T extends { order?: number }>(a: T, b: T) => (a.order ?? 0) - (b.order ?? 0);

function lastById<T>(items: T[], key: (item: T) => string): T[] {
    const found = new Map<string, T>();
    for (const item of items) {
        found.delete(key(item));
        found.set(key(item), item);
    }
    return [...found.values()];
}

export function mergeExtensions(list: BujangExtension[] = []): BujangExtensions {
    const blocks = new Map<string, BujangBlockDefinition>();
    for (const ext of list) {
        for (const block of ext.blocks ?? []) {
            if ((BUILTIN_BLOCK_KINDS as readonly string[]).includes(block.kind)) {
                console.warn(`bujang extension ${ext.name}: block kind "${block.kind}" is built in, ignored`);
                continue;
            }
            blocks.set(block.kind, block);
        }
    }
    const brand: BujangExtensions['brand'] = {};
    for (const ext of list) Object.assign(brand, ext.theme?.brand ?? {});
    return {
        list,
        blocks,
        pages: lastById(list.flatMap((e) => e.pages ?? []), (p) => p.id),
        jobTabs: lastById(list.flatMap((e) => e.jobTabs ?? []), (t) => t.id).sort(byOrder),
        cards: lastById(list.flatMap((e) => e.cards ?? []), (c) => `${c.slot}:${c.id}`).sort(byOrder),
        brand,
    };
}

const EMPTY = mergeExtensions([]);
const ExtensionsContext = createContext<BujangExtensions>(EMPTY);

/** Given by BujangProvider (its `extensions`) */
export const BujangExtensionsProvider: React.FC<{ extensions?: BujangExtension[]; children?: React.ReactNode }> = ({ extensions, children }) => {
    const merged = useMemo(() => (extensions?.length ? mergeExtensions(extensions) : EMPTY), [extensions]);
    return (
        <ExtensionsContext.Provider value={merged}>
            <ExtensionStyles extensions={merged.list} />
            {children}
        </ExtensionsContext.Provider>
    );
};

export function useBujangExtensions(): BujangExtensions {
    return useContext(ExtensionsContext);
}

const declarations = (vars: Record<string, string>) =>
    Object.entries(vars).map(([name, value]) => `  ${name.startsWith('--') ? name : `--${name}`}: ${value};`).join('\n');

/** The CSS of the extensions' themes: light colours outside dark mode, dark ones in it (beats theme.css) */
export function extensionCss(list: BujangExtension[]): string {
    const out: string[] = [];
    for (const ext of list) {
        const { colors, css } = ext.theme ?? {};
        if (colors?.light && Object.keys(colors.light).length) {
            out.push(`:root:not(.dark):not([data-theme="dark"]) {\n${declarations(colors.light)}\n}`);
        }
        if (colors?.dark && Object.keys(colors.dark).length) {
            out.push(`html.dark, html[data-theme="dark"] {\n${declarations(colors.dark)}\n}`);
        }
        if (css) out.push(css);
    }
    return out.join('\n');
}

const ExtensionStyles: React.FC<{ extensions: BujangExtension[] }> = ({ extensions }) => {
    const css = useMemo(() => extensionCss(extensions), [extensions]);
    return css ? <style data-bujang-extensions="">{css}</style> : null;
};

/** The cards of the extensions for `slot`, one under the other (nothing when there are none) */
export const BujangSlot: React.FC<BujangCardProps> = (props) => {
    const { cards } = useBujangExtensions();
    const here = cards.filter((c) => c.slot === props.slot);
    if (!here.length) return null;
    return (
        <>
            {here.map(({ id, render: Card }) => (
                <ExtensionBoundary key={id} name={`card ${id}`}>
                    <Card {...props} />
                </ExtensionBoundary>
            ))}
        </>
    );
};

/** An error in an extension shows in its place instead of taking the page down */
export class ExtensionBoundary extends React.Component<{ name: string; children?: React.ReactNode }, { error: Error | null }> {
    state = { error: null as Error | null };

    static getDerivedStateFromError(error: Error) {
        return { error };
    }

    componentDidCatch(error: Error) {
        console.error(`bujang extension ${this.props.name}:`, error);
    }

    render() {
        if (this.state.error) {
            return (
                <div style={{ padding: 8, fontSize: 12, color: 'var(--color-status-failed)', border: '1px dashed var(--color-border)', borderRadius: 6 }}>
                    {this.props.name} failed: {this.state.error.message}
                </div>
            );
        }
        return this.props.children;
    }
}

/** Side panel entries of the extension pages, under `basePath` */
export function extensionNavItems(extensions: BujangExtensions, basePath = '') {
    const base = normalizeBasePath(basePath);
    return extensions.pages
        .filter((p) => p.nav)
        .sort((a, b) => (a.nav!.order ?? 0) - (b.nav!.order ?? 0))
        .map((p) => ({ view: p.id, label: p.nav!.label, path: `${base}${p.nav!.to ?? p.path}`, icon: p.nav!.icon }));
}

/** Routes of the extension pages, to put in the host's <Routes> next to bujangRouteElements() */
export function extensionRouteElements(extensions: BujangExtensions, basePath = ''): React.ReactElement[] {
    const base = normalizeBasePath(basePath);
    return extensions.pages.map((p) => (
        <Route key={`ext:${p.id}`} path={`${base}${p.path}`} element={<ExtensionBoundary name={`page ${p.id}`}>{p.element}</ExtensionBoundary>} />
    ));
}
