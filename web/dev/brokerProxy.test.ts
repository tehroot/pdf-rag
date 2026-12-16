import { createServer, type IncomingMessage, type Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { brokerHandler, stripInternal, uuid7 } from './brokerProxy.ts'

const DOC = '6f1c0c3e-1111-5222-8333-444455556666'
const RID = '0193f6a2-7b5c-7d3e-9f10-123456789abc'
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

interface Seen {
  method: string
  url: string
  headers: IncomingMessage['headers']
  body: string
}

let upstream: Server
let front: Server
let seen: Seen[]
interface Reply {
  status: number
  headers?: Record<string, string>
  body: string | Buffer
}

let reply: (s: Seen) => Reply
let base: string
let upstreamBase: string

function listen(s: Server): Promise<string> {
  return new Promise((r) =>
    s.listen(0, '127.0.0.1', () => r(`http://127.0.0.1:${(s.address() as AddressInfo).port}`)),
  )
}

beforeEach(async () => {
  seen = []
  reply = () => ({ status: 200, body: '{}' })
  upstream = createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on('data', (c: Buffer) => chunks.push(c))
    req.on('end', () => {
      const s = {
        method: req.method ?? '',
        url: req.url ?? '',
        headers: req.headers,
        body: Buffer.concat(chunks).toString(),
      }
      seen.push(s)
      const r = reply(s)
      res.writeHead(r.status, { 'Content-Type': 'application/json', ...r.headers })
      res.end(r.body)
    })
  })
  upstreamBase = await listen(upstream)
  const handler = brokerHandler({ target: upstreamBase, now: () => 1_000_000 })
  front = createServer((req, res) =>
    handler(req as never, res, () => {
      res.statusCode = 599
      res.end()
    }),
  )
  base = await listen(front)
})

afterEach(() => {
  upstream.close()
  front.close()
})

const post = (body: unknown, headers: Record<string, string> = {}) =>
  fetch(`${base}/api/search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(body),
  })

describe('dev broker proxy', () => {
  it('adds request_id and deadline_ms, and strips internal from the search response', async () => {
    reply = () => ({
      status: 200,
      body: JSON.stringify({ request_id: RID, hits: [], internal: { embedding: { visual: 'x' } } }),
    })
    const res = await post({ query: 'infrared', mode: 'auto' })
    const body = (await res.json()) as Record<string, unknown>

    expect(res.status).toBe(200)
    expect(body).not.toHaveProperty('internal')
    expect(body.request_id).toBe(RID)
    const sent = JSON.parse(seen[0]?.body ?? '{}') as Record<string, unknown>
    expect(seen[0]?.url).toBe('/v1/search')
    expect(sent.query).toBe('infrared')
    expect(sent.request_id).toMatch(UUID7)
    expect(sent.deadline_ms).toBe(1_000_000 + 20_000)
  })

  it('strips internal from error bodies too, and passes status and Retry-After', async () => {
    reply = () => ({
      status: 503,
      headers: { 'Retry-After': '1' },
      body: JSON.stringify({ error: { code: 'busy', message: 'busy' }, internal: {} }),
    })
    const res = await post({ query: 'q' })
    expect(res.status).toBe(503)
    expect(res.headers.get('retry-after')).toBe('1')
    expect(await res.json()).toEqual({ error: { code: 'busy', message: 'busy' } })
  })

  it('refuses fields that are not in PublicSearchRequest, without an upstream call', async () => {
    for (const body of [{ query: 'q', request_id: RID }, { query: 'q', filter: {} }, ['q'], 'q']) {
      const res = await post(body)
      expect(res.status).toBe(400)
      expect(((await res.json()) as { error: { code: string } }).error.code).toBe('bad_request')
    }
    expect(seen).toHaveLength(0)
  })

  it('passes page bytes, ETag and If-None-Match through', async () => {
    reply = (s): Reply =>
      s.headers['if-none-match'] === '"abc"'
        ? { status: 304, headers: { ETag: '"abc"' }, body: '' }
        : {
            status: 200,
            headers: { 'Content-Type': 'image/png', ETag: '"abc"' },
            body: Buffer.from([0x89, 0x50]),
          }
    const res = await fetch(`${base}/api/page/${DOC}/4?w=512`)
    expect(res.status).toBe(200)
    expect(res.headers.get('etag')).toBe('"abc"')
    expect(new Uint8Array(await res.arrayBuffer())).toEqual(new Uint8Array([0x89, 0x50]))
    expect(seen[0]?.url).toBe(`/v1/page/${DOC}/4?w=512`)

    const again = await fetch(`${base}/api/page/${DOC}/4?w=512`, { headers: { 'If-None-Match': '"abc"' } })
    expect(again.status).toBe(304)
  })

  it('passes the overlay through', async () => {
    reply = () => ({ status: 200, body: '{"h":1}' })
    const res = await fetch(`${base}/api/overlay/${RID}/${DOC}/4`)
    expect(await res.json()).toEqual({ h: 1 })
    expect(seen[0]?.url).toBe(`/v1/overlay/${RID}/${DOC}/4`)
  })

  it('answers 404 with no body for every other /api path, healthz included', async () => {
    for (const p of [
      '/api/healthz',
      '/api',
      '/api/page/x/1',
      `/api/page/${DOC}/4?w=300`,
      '/api/v1/search',
      '/api/ingest/directory',
    ]) {
      const res = await fetch(base + p)
      expect(res.status, p).toBe(404)
      expect(await res.text()).toBe('')
    }
    expect(seen).toHaveLength(0)
  })

  it('refuses a request that another site started', async () => {
    const res = await post({ query: 'q' }, { Origin: 'https://evil.example' })
    expect(res.status).toBe(403)
    expect(seen).toHaveLength(0)
  })

  it('leaves non-/api paths to the next middleware', async () => {
    expect((await fetch(`${base}/src/main.tsx`)).status).toBe(599)
  })

  it('maps an unreachable server-search to 503 backend_unavailable', async () => {
    upstream.close()
    const handler = brokerHandler({ target: 'http://127.0.0.1:1' })
    const s = createServer((req, res) => handler(req as never, res, () => res.end()))
    const url = await listen(s)
    const res = await fetch(`${url}/api/search`, { method: 'POST', body: '{"query":"q"}' })
    expect(res.status).toBe(503)
    expect(((await res.json()) as { error: { code: string } }).error.code).toBe('backend_unavailable')
    s.close()
  })
})

describe('uuid7 and stripInternal', () => {
  it('uuid7 has version 7, variant 10 and the time in the first 48 bits', () => {
    const id = uuid7(0x0193f6a27b5c)
    expect(id).toMatch(UUID7)
    expect(id.replace(/-/g, '').slice(0, 12)).toBe('0193f6a27b5c')
  })

  it('stripInternal keeps other bodies unchanged', () => {
    expect(stripInternal('not json')).toBe('not json')
    expect(JSON.parse(stripInternal('{"a":1,"internal":2}'))).toEqual({ a: 1 })
  })
})
