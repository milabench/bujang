import type { Plugin } from 'vite';

export declare const SHARED_GLOBAL: '__BUJANG_SHARED__';
export declare const SHARED_MODULES: string[];

export interface BujangExtensionViteOptions {
    /** the module whose default export is the extension. Default "src/extension.tsx" */
    entry?: string;
    /** where the built module goes: the folder of the Python plugin's `ui_extension`. Default "dist" */
    outDir?: string;
    /** name of the built module. Default "index.js" */
    fileName?: string;
}

export declare function bujangExtensionVite(options?: BujangExtensionViteOptions): Plugin;
