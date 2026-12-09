// Vite plugin to build a bujang UI extension loaded at run time (Plugin.ui_extension of a Python plugin).
//
//     // vite.config.ts of the extension
//     import { defineConfig } from 'vite';
//     import react from '@vitejs/plugin-react';
//     import { bujangExtensionVite } from '@milabench/bujang/vite';
//
//     export default defineConfig({
//         plugins: [react(), bujangExtensionVite({ entry: 'src/extension.tsx', outDir: '../my_pkg/ui' })],
//     });
//
// The shared modules are not bundled: their imports read the copies of the bujang app
// (globalThis.__BUJANG_SHARED__, see ui/src/app/runtime.ts), so the extension uses the app's React, Chakra
// theme, router, query client and bujang context. Everything else (react-icons, a chart library) is bundled.
import { resolve } from 'node:path';

export const SHARED_GLOBAL = '__BUJANG_SHARED__';

// keep in sync with SHARED_MODULES of ui/src/app/runtime.ts
export const SHARED_MODULES = [
    'react',
    'react-dom',
    'react/jsx-runtime',
    '@chakra-ui/react',
    '@tanstack/react-query',
    'react-router-dom',
    '@milabench/bujang',
];

const PREFIX = '\0bujang-shared:';

export function bujangExtensionVite(options = {}) {
    const { entry = 'src/extension.tsx', outDir = 'dist', fileName = 'index.js' } = options;
    return {
        name: 'bujang-extension',
        enforce: 'pre',
        config(config) {
            const root = config.root ?? process.cwd();
            return {
                define: { 'process.env.NODE_ENV': JSON.stringify(process.env.NODE_ENV ?? 'production') },
                build: {
                    outDir: resolve(root, outDir),
                    emptyOutDir: true,
                    cssCodeSplit: false,
                    lib: {
                        entry: resolve(root, entry),
                        formats: ['es'],
                        fileName: () => fileName,
                    },
                },
            };
        },
        resolveId(id) {
            return SHARED_MODULES.includes(id) ? PREFIX + id : null;
        },
        load(id) {
            if (!id.startsWith(PREFIX)) return null;
            const name = id.slice(PREFIX.length);
            return {
                code: [
                    `const shared = globalThis[${JSON.stringify(SHARED_GLOBAL)}];`,
                    `if (!shared || !shared[${JSON.stringify(name)}]) throw new Error(${JSON.stringify(`bujang extension: ${name} is not shared by the app (load the extension from BujangApp)`)});`,
                    `export const __bujang_ns = shared[${JSON.stringify(name)}];`,
                    'export default __bujang_ns.default;',
                ].join('\n'),
                syntheticNamedExports: '__bujang_ns',
            };
        },
    };
}
