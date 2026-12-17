import { afterEach, describe, expect, it, vi } from 'vitest'
import { pageCopyFetch, pageCopyUrl, pageUrl } from '../src/api/client'

const DOC = '6f1c0c3e-1111-5222-8333-444455556666'

afterEach(() => vi.unstubAllGlobals())

describe('the direct page copy (plan page-direct-v1)', () => {
  it('maps a broker page URL to its immutable copy; any other URL to null', () => {
    expect(pageCopyUrl(pageUrl(DOC, 4, 256))).toBe(`/pages/${DOC}/4/256.png`)
    expect(pageCopyUrl(pageUrl(DOC, 123456, 1024))).toBe(`/pages/${DOC}/123456/1024.png`)
    expect(pageCopyUrl(`/api/page/${DOC}/4?w=300`)).toBeNull()
    expect(pageCopyUrl(`/api/page/../4?w=256`)).toBeNull()
    expect(pageCopyUrl(`/pages/${DOC}/4/256.png`)).toBeNull()
  })

  it('a copy that exists: its URL', async () => {
    vi.stubGlobal(
      'fetch',
      async () => new Response('png', { status: 200, headers: { 'Content-Type': 'image/png' } }),
    )
    expect(await pageCopyFetch(`/pages/${DOC}/4/256.png`)).toEqual({ url: `/pages/${DOC}/4/256.png` })
  })

  it('no copy yet (403 or 404), another status, a non-image body or a network fault: null', async () => {
    for (const r of [
      new Response('<Error/>', { status: 403, headers: { 'Content-Type': 'application/xml' } }),
      new Response(null, { status: 404 }),
      new Response(null, { status: 503 }),
      new Response('<html>', { status: 200, headers: { 'Content-Type': 'text/html' } }),
    ]) {
      vi.stubGlobal('fetch', async () => r)
      expect(await pageCopyFetch(`/pages/${DOC}/4/256.png`)).toBeNull()
    }
    vi.stubGlobal('fetch', async () => {
      throw new TypeError('network')
    })
    expect(await pageCopyFetch(`/pages/${DOC}/4/256.png`)).toBeNull()
  })
})
