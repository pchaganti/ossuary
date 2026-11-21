import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Two self-contained bundles, one per manifest entry: `dist/index.mjs` is the Graveyard page and
// `dist/docket-panel.mjs` is the Docket panel tab (the Inspector is a view inside it). They are built
// by two runs of this config, selected by `--mode`, so neither imports a shared chunk the host would
// have to serve. Every host module is external: the dashboard's import map resolves these bare
// specifiers to its own instances.
export const HOST_MODULES = [
  'react',
  'react-dom',
  'react/jsx-runtime',
  '@kirocrew/app-sdk',
  '@kirocrew/app-sdk/ui',
]

const ENTRIES: Record<string, string> = {
  index: 'src/index.tsx',
  'docket-panel': 'src/docket-panel.tsx',
}

export default defineConfig(({ mode }) => {
  const entry = ENTRIES[mode]
  if (!entry) throw new Error(`build with --mode index or --mode docket-panel, not ${mode}`)
  return {
    plugins: [react()],
    // A browser has no `process`; the bundle is a production build, so say so.
    define: { 'process.env.NODE_ENV': JSON.stringify('production') },
    build: {
      lib: { entry, formats: ['es'], fileName: () => `${mode}.mjs` },
      outDir: 'dist',
      emptyOutDir: mode === 'index',
      // Committed and readable for review: the install path is a plain clone with no build step.
      minify: false,
      sourcemap: false,
      rollupOptions: { external: HOST_MODULES },
    },
  }
})
