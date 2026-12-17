import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

// The link-preview tags of index.html (web/README.md "Link preview"). Crawlers need absolute
// URLs, so index.html names the site host; this test keeps it equal to infra/cdk.json.
const web = path.join(import.meta.dirname, '..')
const html = fs.readFileSync(path.join(web, 'index.html'), 'utf8')
const cdk = JSON.parse(fs.readFileSync(path.join(web, '..', 'infra', 'cdk.json'), 'utf8')) as {
  context: Record<string, unknown>
}
const siteDomain = cdk.context['pdf-rag:siteDomain']

function meta(attr: 'property' | 'name', key: string): string {
  const m = new RegExp(`<meta\\s+${attr}="${key}"\\s+content="([^"]*)"`).exec(html.replace(/\s+/g, ' '))
  if (!m?.[1]) throw new Error(`index.html: no <meta ${attr}="${key}">`)
  return m[1]
}

/** Width and height from the IHDR chunk of a PNG. */
function pngSize(file: string): [number, number] {
  const b = fs.readFileSync(file)
  expect(b.subarray(1, 4).toString('latin1')).toBe('PNG')
  expect(b.subarray(12, 16).toString('latin1')).toBe('IHDR')
  return [b.readUInt32BE(16), b.readUInt32BE(20)]
}

describe('index.html link preview', () => {
  it('uses absolute https URLs on the site domain of infra/cdk.json', () => {
    expect(typeof siteDomain).toBe('string')
    expect(meta('property', 'og:url')).toBe(`https://${String(siteDomain)}/`)
    const image = new URL(meta('property', 'og:image'))
    expect(image.protocol).toBe('https:')
    expect(image.host).toBe(siteDomain)
  })

  it('names an image in public/ with the size the tags give, small enough for chat apps', () => {
    const file = path.join(web, 'public', new URL(meta('property', 'og:image')).pathname)
    expect(fs.existsSync(file)).toBe(true)
    expect(pngSize(file)).toEqual([
      Number(meta('property', 'og:image:width')),
      Number(meta('property', 'og:image:height')),
    ])
    expect(meta('property', 'og:image:type')).toBe('image/png')
    expect(fs.statSync(file).size).toBeLessThan(300 * 1024)
    expect(meta('property', 'og:image:alt').length).toBeGreaterThan(0)
  })

  it('has no counts in the text (they would go stale at the next map generation)', () => {
    for (const text of [
      meta('name', 'description'),
      meta('property', 'og:description'),
      meta('property', 'og:title'),
      meta('property', 'og:image:alt'),
    ])
      expect(text).not.toMatch(/\d/)
  })

  it('asks for the large image card and has a favicon in public/', () => {
    expect(meta('name', 'twitter:card')).toBe('summary_large_image')
    const icon = /<link rel="icon" type="image\/svg\+xml" href="([^"]+)"/.exec(html)?.[1]
    expect(icon).toBeDefined()
    expect(fs.existsSync(path.join(web, 'public', icon ?? ''))).toBe(true)
  })

  it('has a robots.txt that allows the site and keeps crawlers off /api/', () => {
    const robots = fs.readFileSync(path.join(web, 'public', 'robots.txt'), 'utf8')
    expect(robots).toMatch(/^User-agent: \*$/m)
    expect(robots).toMatch(/^Allow: \/$/m)
    expect(robots).toMatch(/^Disallow: \/api\/$/m)
    expect(robots).not.toMatch(/^Disallow: \/$/m)
  })
})
