import { randomBytes } from 'node:crypto'
import type { IncomingMessage, ServerResponse } from 'node:http'
import type { Connect, Plugin } from 'vite'

/**
 * Dev-only stand-in for the broker (public-search §4, contract `x-broker-path`). The browser calls
 * /api/*; this middleware calls server-search /v1/* and behaves like the broker on the way:
 *
 * - POST /api/search: accepts only `PublicSearchRequest` {query, kb?, top_k?, mode?}; adds request_id
 *   (UUIDv7) and deadline_ms; removes `internal` (the query vectors) from EVERY response, so the browser
 *   never sees them, also not in dev;
 * - GET /api/page/{doc}/{page}?w= and GET /api/overlay/{rid}/{doc}/{page}: passed through;
 * - anything else under /api (also healthz): 404 with no body.
 *
 * It serves only this machine and this app: a non-loopback caller or a request that another site
 * started gets 403 (the same rule as the roman sky map proxy).
 */

export interface BrokerOptions {
  /** server-search root, for example http://127.0.0.1:8085 (an ssh tunnel to the C240) */
  target: string
  now?: () => number
  requestId?: () => string
  /** milliseconds from now; the broker's deadline while capacity is low (public-search §4.4) */
  deadlineMs?: number
}

const PUBLIC_FIELDS = new Set(['query', 'kb', 'top_k', 'mode'])
const BODY_MAX = 64 * 1024
const LOOPBACK = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])
const UUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
const PAGE_RE = new RegExp(`^/api/page/(${UUID})/(\\d{1,6})(\\?w=(256|512|1024))?$`)
const OVERLAY_RE = new RegExp(`^/api/overlay/(${UUID})/(${UUID})/(\\d{1,6})$`)

/** RFC 9562 UUIDv7: 48-bit Unix ms, version 7, variant 10, random rest. */
export function uuid7(now: number = Date.now()): string {
  const b = randomBytes(16)
  let t = BigInt(now)
  for (let i = 5; i >= 0; i--) {
    b[i] = Number(t & 0xffn)
    t >>= 8n
  }
  b[6] = ((b[6] ?? 0) & 0x0f) | 0x70
  b[8] = ((b[8] ?? 0) & 0x3f) | 0x80
  const h = b.toString('hex')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

function sendJson(res: ServerResponse, status: number, body: unknown, extra: Record<string, string> = {}) {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json')
  for (const [k, v] of Object.entries(extra)) res.setHeader(k, v)
  res.end(JSON.stringify(body))
}

function errorBody(code: string, message: string) {
  return { error: { code, message } }
}

/** Remove `internal` from a JSON object body (the broker's one change to the search response). */
export function stripInternal(text: string): string {
  try {
    const v: unknown = JSON.parse(text)
    if (v && typeof v === 'object' && !Array.isArray(v) && 'internal' in v) {
      delete (v as Record<string, unknown>).internal
    }
    return JSON.stringify(v)
  } catch {
    return text
  }
}

function readBody(req: IncomingMessage): Promise<Buffer | null> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = []
    let size = 0
    req.on('data', (c: Buffer) => {
      size += c.length
      if (size > BODY_MAX) {
        resolve(null)
        req.destroy()
      } else chunks.push(c)
    })
    req.on('end', () => resolve(Buffer.concat(chunks)))
    req.on('error', reject)
  })
}

function allowed(req: IncomingMessage): boolean {
  if (!LOOPBACK.has(req.socket.remoteAddress ?? '')) return false
  const origin = req.headers.origin
  const site = req.headers['sec-fetch-site']
  if (origin != null) return origin === `http://${req.headers.host}`
  return site == null || site === 'same-origin' || site === 'none'
}

export function brokerHandler(opts: BrokerOptions): Connect.NextHandleFunction {
  const target = opts.target.replace(/\/$/, '')
  const now = opts.now ?? Date.now
  const newId = opts.requestId ?? (() => uuid7(now()))
  const deadline = opts.deadlineMs ?? 20_000

  async function upstream(res: ServerResponse, path: string, init: RequestInit, json: boolean) {
    let r: Response
    try {
      r = await fetch(target + path, init)
    } catch {
      return sendJson(
        res,
        503,
        errorBody('backend_unavailable', 'A search backend is not available. Retry later.'),
        {
          'Retry-After': '5',
        },
      )
    }
    res.statusCode = r.status
    for (const h of ['content-type', 'etag', 'retry-after', 'cache-control']) {
      const v = r.headers.get(h)
      if (v) res.setHeader(h, v)
    }
    if (json || (r.headers.get('content-type') ?? '').includes('json')) {
      res.end(stripInternal(await r.text()))
    } else {
      res.end(Buffer.from(await r.arrayBuffer()))
    }
  }

  return (req, res, next) => {
    const url = req.url ?? ''
    if (url !== '/api' && !url.startsWith('/api/')) return next()
    if (!allowed(req)) {
      res.statusCode = 403
      res.end()
      return
    }
    void (async () => {
      if (req.method === 'POST' && url === '/api/search') {
        const raw = await readBody(req)
        if (raw == null)
          return sendJson(res, 413, errorBody('body_too_large', 'The request body is too large.'))
        let body: unknown
        try {
          body = JSON.parse(raw.toString('utf8'))
        } catch {
          body = null
        }
        if (
          !body ||
          typeof body !== 'object' ||
          Array.isArray(body) ||
          Object.keys(body).some((k) => !PUBLIC_FIELDS.has(k))
        )
          return sendJson(res, 400, errorBody('bad_request', 'The request is not valid.'))
        const full = {
          ...(body as Record<string, unknown>),
          request_id: newId(),
          deadline_ms: now() + deadline,
        }
        return upstream(
          res,
          '/v1/search',
          { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(full) },
          true,
        )
      }
      if (req.method === 'GET' && PAGE_RE.test(url)) {
        const inm = req.headers['if-none-match']
        return upstream(
          res,
          url.replace(/^\/api\//, '/v1/'),
          { headers: inm ? { 'If-None-Match': inm } : {} },
          false,
        )
      }
      if (req.method === 'GET' && OVERLAY_RE.test(url)) {
        return upstream(res, url.replace(/^\/api\//, '/v1/'), {}, true)
      }
      res.statusCode = 404
      res.end()
    })().catch(() => sendJson(res, 500, errorBody('internal', 'Internal error.')))
  }
}

export function brokerProxy(opts: BrokerOptions): Plugin {
  const handler = brokerHandler(opts)
  return {
    name: 'dev-broker-proxy',
    configureServer: (s) => void s.middlewares.use(handler),
    configurePreviewServer: (s) => void s.middlewares.use(handler),
  }
}
