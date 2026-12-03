import { defineConfig } from 'vite';

const vercel = process.env.ICARUS_VERCEL_BUILD === '1';
const productionHost = process.env.VERCEL_PROJECT_PRODUCTION_URL;
const canonical = vercel && process.env.VERCEL_ENV === 'production' &&
  /^[a-z0-9.-]+$/i.test(productionHost ?? '') ? `https://${productionHost}/` : null;

export default defineConfig({
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  plugins: canonical ? [{
    name: 'icarus-production-canonical',
    transformIndexHtml(html) {
      return html.replaceAll('content="/icarus-social.jpg"', `content="${canonical}icarus-social.jpg"`)
        .replace('<meta name="robots" content="noindex, follow" />',
          `<meta name="robots" content="index, follow" />\n    <link rel="canonical" href="${canonical}" />\n    <meta property="og:url" content="${canonical}" />`);
    },
  }] : [],
  build: vercel ? {
    rollupOptions: {
      output: {
        entryFileNames: 'assets/icarus.js',
        assetFileNames: asset => asset.names.some(name => name.endsWith('.css'))
          ? 'assets/icarus.css' : 'assets/[name]-[hash][extname]',
      },
    },
  } : undefined,
});
