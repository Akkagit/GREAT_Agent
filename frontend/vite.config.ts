import { readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import type { Connect, Plugin } from 'vite'
import { configDefaults, defineConfig } from 'vitest/config'
import release from './desktop-release.json' with { type: 'json' }
import { desktop } from './src/desktopRelease.ts'

// FastAPI provides these routes for a deployed build. Local Vite previews
// use the same links without requiring the Windows binary in the source tree.
const previewHome: Connect.NextHandleFunction = (req, res, next) => {
  const url = new URL(req.url ?? '/', 'http://localhost')
  if (url.pathname === '/' && !url.search) req.url = '/home.html'
  if (url.pathname === desktop.download) {
    res.writeHead(307, { Location: desktop.mirror }).end()
    return
  }
  if (url.pathname === desktop.checksum) {
    res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' })
      .end(desktop.sha256 + '  ' + desktop.filename + '\n')
    return
  }
  next()
}

const homepage: Plugin = {
  name: 'great-homepage',
  configureServer(server) { server.middlewares.use(previewHome) },
  configurePreviewServer(server) { server.middlewares.use(previewHome) },
  transformIndexHtml(html, context) {
    if (context.path !== '/home.html') return
    const page = html.replace(/\{\{desktop\.(\w+)\}\}/g, (_, key: string) => {
      if (!Object.hasOwn(desktop, key)) throw new Error('Unknown release field ' + key)
      return desktop[key as keyof typeof desktop]
    })
    // The first paint includes the satellite even when the image request stalls.
    const preview = readFileSync(new URL('./gnss-preview.webp', import.meta.url)).toString('base64')
    const css = readFileSync(new URL('./public/home/site.css', import.meta.url), 'utf8')
    return {
      html: page,
      tags: [
        { tag: 'style', injectTo: 'head', children: `:root{--satellite-preview:url("data:image/webp;base64,${preview}")}\n${css}` },
        { tag: 'script', injectTo: 'body', children: readFileSync(new URL('./public/home/site.js', import.meta.url), 'utf8') },
      ],
    }
  },
  generateBundle() {
    this.emitFile({ type: 'asset', fileName: 'home/release.json', source: JSON.stringify(release) })
  },
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => ({
  plugins: [react(), mode !== 'workbench' && homepage],
  build: { rolldownOptions: { input: mode === 'workbench' ? ['index.html'] : ['index.html', 'home.html'] } },
  test: {
    environment: 'jsdom',
    // Archived releases may contain their own test files and partial source snapshots.
    exclude: [...configDefaults.exclude, '.releases/**', '.codex_work/**'],
    setupFiles: './src/tests/setup.ts',
    css: true,
    // Bundle the real UI library once instead of loading its deep module tree
    // separately in every jsdom worker on Windows.
    deps: { optimizer: { client: { enabled: true, include: ['antd'] } } },
    // Windows cold-start I/O can exhaust Vitest's worker startup deadline when
    // every jsdom environment starts together. Reuse one worker there.
    maxWorkers: process.platform === 'win32' ? 1 : undefined,
    pool: process.platform === 'win32' ? 'vmThreads' : 'forks',
  },
}))
