import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import type { Plugin } from 'vite'
import { defineConfig } from 'vitest/config'

// Two separate builds. The addresses are the only settings; nothing secret belongs in a frontend.
const TARGETS = {
  demo: { title: 'Strategic Intelligence demo', api: 'http://127.0.0.1:8001', auth: '', port: 5174 },
  internal: {
    title: 'Strategic Intelligence',
    api: 'http://127.0.0.1:8000',
    auth: 'http://127.0.0.1:9999',
    port: 5173,
  },
}

const LOOPBACK = ['127.0.0.1', 'localhost']

/** Tells the browser which addresses this page may talk to, so injected code cannot send data out. */
function contentSecurityPolicy(connect: string[]): Plugin {
  const policy = [
    "default-src 'self'",
    `connect-src ${connect.filter(Boolean).join(' ')}`,
    "img-src 'self' data:",
    "style-src 'self' 'unsafe-inline'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
  ].join('; ')
  return {
    name: 'content-security-policy',
    apply: 'build',
    transformIndexHtml: () => [
      {
        tag: 'meta',
        attrs: { 'http-equiv': 'Content-Security-Policy', content: policy },
        injectTo: 'head-prepend',
      },
    ],
  }
}

export default defineConfig(({ mode }) => {
  const name = mode === 'internal' ? 'internal' : 'demo'
  const target = TARGETS[name]
  const api = process.env.WEB_API_URL ?? target.api
  const auth = target.auth && (process.env.WEB_AUTH_URL ?? target.auth)
  if (name === 'internal' && ![api, auth].every((url) => LOOPBACK.includes(new URL(url).hostname))) {
    throw new Error('The internal dashboard may only use services on this computer')
  }
  return {
    plugins: [react(), tailwindcss(), contentSecurityPolicy([api, auth])],
    define: {
      __APP__: JSON.stringify({ mode: name, title: target.title, api, auth }),
    },
    server: { host: '127.0.0.1', port: target.port, strictPort: true },
    preview: { host: '127.0.0.1', port: target.port, strictPort: true },
    build: { outDir: `dist/${name}`, chunkSizeWarningLimit: 900 },
    test: {
      environment: 'jsdom',
      environmentOptions: { jsdom: { url: 'http://127.0.0.1:5174' } },
      include: ['src/**/*.test.{ts,tsx}'],
      setupFiles: ['src/test/setup.ts'],
      restoreMocks: true,
    },
  }
})
