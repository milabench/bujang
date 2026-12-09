import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { bujangExtensionVite } from '@milabench/bujang/vite';

// the built module goes next to the Python package: Plugin.ui_extension points to it
export default defineConfig({
    plugins: [react(), bujangExtensionVite({ entry: 'src/extension.tsx', outDir: '../bujang_example_ui/ui' })],
});
