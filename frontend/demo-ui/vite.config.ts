import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Vite + Vitest shared config. The demo is a single-page mock-first surface:
// no router, no state library, no CSS framework — intentionally minimal.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: false,
    proxy: {
      // Thin local Personal Action API (stdlib backend server on 127.0.0.1:8765).
      '/api': { target: 'http://127.0.0.1:8765', changeOrigin: false },
    },
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.{ts,tsx}'],
  },
})