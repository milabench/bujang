// Library build: ESM dist/index.js, every dependency and peer externalized.
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { copyFileSync, mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import pkg from './package.json';

const externals = [
    ...Object.keys(pkg.peerDependencies ?? {}),
    ...Object.keys((pkg as { dependencies?: Record<string, string> }).dependencies ?? {}),
    'react/jsx-runtime',
];

export default defineConfig({
    plugins: [
        react(),
        {
            name: 'bujang-copy-theme',
            closeBundle() {
                mkdirSync(resolve(__dirname, 'dist'), { recursive: true });
                copyFileSync(resolve(__dirname, 'src/theme.css'), resolve(__dirname, 'dist/theme.css'));
            },
        },
    ],
    build: {
        outDir: 'dist',
        emptyOutDir: true,
        sourcemap: true,
        lib: {
            entry: resolve(__dirname, 'src/index.ts'),
            formats: ['es'],
            fileName: () => 'index.js',
        },
        rollupOptions: {
            external: (id) => externals.some((dep) => id === dep || id.startsWith(`${dep}/`)),
        },
    },
});
