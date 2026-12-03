import { defineConfig } from 'vite';

export default defineConfig({
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: process.env.ICARUS_VERCEL_BUILD === '1' ? {
    rollupOptions: {
      output: {
        entryFileNames: 'assets/icarus.js',
        assetFileNames: asset => asset.names.some(name => name.endsWith('.css'))
          ? 'assets/icarus.css' : 'assets/[name]-[hash][extname]',
      },
    },
  } : undefined,
});
