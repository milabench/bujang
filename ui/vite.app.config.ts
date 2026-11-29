// Standalone app (ui/app): `npm run dev` with an /api proxy, `npm run build:app`
// writes the bundle the default Python server serves (bujang/cli/serve/static).
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { resolve } from 'node:path';

export default defineConfig({
    root: resolve(__dirname, 'app'),
    base: '/',
    plugins: [react()],
    build: {
        outDir: resolve(__dirname, '../bujang/cli/serve/static'),
        emptyOutDir: true,
        chunkSizeWarningLimit: 2000,
    },
    server: {
        proxy: {
            '/api': {
                target: process.env.BUJANG_API ?? 'http://localhost:8000',
                changeOrigin: true,
            },
        },
    },
});
