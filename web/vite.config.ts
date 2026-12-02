import react from '@vitejs/plugin-react'
import { readFileSync } from 'node:fs'
import { defineConfig } from 'vitest/config'

// The app's version, set in package.json alone (scripts/release.sh writes it), built in as
// __APP_VERSION__ and read by the server and the native app's Tauri config too.
const { version } = JSON.parse(
  readFileSync(new URL('./package.json', import.meta.url), 'utf8'),
) as {
  version: string
}

// The API runs separately in development (`uvicorn app.main:app --reload`); the dev
// server forwards API calls to it, so the browser sees one origin as in production.
const api = process.env.PYQXEL_API ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  define: { __APP_VERSION__: JSON.stringify(version) },
  server: {
    proxy: {
      '/api/v1/ws': { target: api.replace(/^http/, 'ws'), ws: true },
      '/api': api,
      '/health': api,
    },
  },
  // The Python runner's worker loads Pyodide with a dynamic import, which needs ES modules.
  worker: { format: 'es' },
  build: {
    // The ECharts chunk (charts, axes, tooltips, heatmap) is about 220 kB gzipped.
    chunkSizeWarningLimit: 700,
    // ECharts is large; keep it in its own long-cached chunk.
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          if (id.includes('node_modules/echarts') || id.includes('node_modules/zrender')) {
            return 'echarts'
          }
          return undefined
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    // The browser tests in e2e/ run in Playwright, not here.
    include: ['src/**/*.test.{ts,tsx}'],
  },
})
