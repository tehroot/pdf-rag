import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import type { Connect, Plugin } from 'vite'

/**
 * Dev and preview: serve the public map files at /map/* with the production layout
 * (/map/current.json, /map/<generation>/…). The directory is MAP_DATA_DIR, default
 * web/public-data/map (a copy of a real publish set, git-ignored); if that is missing, the
 * synthetic generation of the tests (e2e/fixtures/map, generation t0).
 */
export function mapDir(root: string, configured: string | undefined): string {
  const dir = path.resolve(root, configured || 'public-data/map')
  return existsSync(dir) ? dir : path.resolve(root, 'e2e/fixtures/map')
}

const TYPES: Record<string, string> = { '.json': 'application/json', '.bin': 'application/octet-stream' }

export function mapHandler(dir: string): Connect.NextHandleFunction {
  return (req, res, next) => {
    const url = (req.url ?? '').split('?')[0] ?? ''
    if (!url.startsWith('/map/')) return next()
    const file = path.resolve(dir, '.' + decodeURIComponent(url.slice('/map'.length)))
    const type = TYPES[path.extname(file)]
    if (
      req.method !== 'GET' ||
      !file.startsWith(dir + path.sep) ||
      !type ||
      !existsSync(file) ||
      !statSync(file).isFile()
    ) {
      res.statusCode = 404
      res.end()
      return
    }
    res.setHeader('Content-Type', type)
    // current.json names the live generation and relations.json is a mutable manifest (new kinds
    // appear later): both no-cache. The data files of a generation never change.
    const mutable = url === '/map/current.json' || url.endsWith('/relations.json')
    res.setHeader('Cache-Control', mutable ? 'no-cache' : 'public, max-age=31536000, immutable')
    res.end(readFileSync(file))
  }
}

export function mapStatic(dir: string): Plugin {
  const handler = mapHandler(dir)
  return {
    name: 'dev-map-static',
    configureServer: (s) => void s.middlewares.use(handler),
    configurePreviewServer: (s) => void s.middlewares.use(handler),
  }
}
