import { createServer, request, type Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import path from 'node:path'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { mapDir, mapHandler } from './mapStatic.ts'

const fixtures = path.resolve(import.meta.dirname, '../e2e/fixtures/map')
let server: Server
let base: string

beforeAll(async () => {
  const handler = mapHandler(fixtures)
  server = createServer((req, res) =>
    handler(req as never, res, () => {
      res.statusCode = 599
      res.end()
    }),
  )
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r))
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
})

afterAll(() => server.close())

describe('dev map file server', () => {
  it('serves current.json with no-cache and generation files as immutable', async () => {
    const cur = await fetch(`${base}/map/current.json`)
    expect(await cur.json()).toEqual({ generation: 't0' })
    expect(cur.headers.get('cache-control')).toBe('no-cache')
    const meta = await fetch(`${base}/map/t0/meta.json`)
    expect(meta.headers.get('cache-control')).toContain('immutable')
    const rel = await fetch(`${base}/map/t0/relations.json`)
    expect(rel.headers.get('cache-control')).toBe('no-cache')
    const tile = await fetch(`${base}/map/t0/tiles/0/0/0.bin`)
    expect(tile.headers.get('content-type')).toBe('application/octet-stream')
    expect(new TextDecoder().decode((await tile.arrayBuffer()).slice(0, 4))).toBe('CMTL')
  })

  it('answers 404 outside the folder, for other types and for missing files', async () => {
    for (const p of ['/map/t0/nope.bin', '/map/t0/', '/map/t0/meta.txt']) {
      expect((await fetch(base + p)).status, p).toBe(404)
    }
    // fetch normalizes dot segments (also %2e%2e); a raw client can send them as they are
    const raw = (path: string) =>
      new Promise<number>((resolve, reject) =>
        request(`${base}/`, { path }, (res) => {
          res.resume()
          resolve(res.statusCode ?? 0)
        })
          .on('error', reject)
          .end(),
      )
    expect(await raw('/map/../package.json')).toBe(404)
    expect(await raw('/map/%2e%2e/package.json')).toBe(404)
    expect(await raw('/map/t0/..%2f..%2fpackage.json')).toBe(404)
    expect((await fetch(`${base}/other`)).status).toBe(599)
  })

  it('falls back to the synthetic generation when the configured folder is missing', () => {
    expect(mapDir(path.resolve(import.meta.dirname, '..'), 'no/such/dir')).toBe(fixtures)
  })
})
