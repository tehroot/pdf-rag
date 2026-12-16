import { describe, expect, it } from 'vitest'
import { DEFAULT_KINDS, parseRelFilter, withRelFilter } from '../src/map/relFilter'

describe('Relations filter in the URL (M7 step 3)', () => {
  it('defaults: similar pages, same document, related documents; strength 0; 1 hop; all', () => {
    expect(parseRelFilter(new URLSearchParams(''))).toEqual({
      kinds: DEFAULT_KINDS,
      rmin: 0,
      hops: 1,
      scope: 'all',
      focusDoc: null,
      dups: false,
    })
  })

  it('round-trips; the defaults leave no parameters; other params stay', () => {
    const f = {
      kinds: ['sim', 'topic'] as const,
      rmin: 0.6,
      hops: 2 as const,
      scope: 'region' as const,
      focusDoc: '0a0b0c0d-1111-5222-8333-444455556666',
      dups: true,
    }
    const next = withRelFilter(new URLSearchParams('q=radar'), { ...f, kinds: [...f.kinds] })
    expect(next.get('q')).toBe('radar')
    expect(parseRelFilter(next)).toEqual({ ...f, kinds: ['sim', 'topic'] })
    expect(
      withRelFilter(new URLSearchParams('q=radar'), parseRelFilter(new URLSearchParams(''))).toString(),
    ).toBe('q=radar')
  })

  it('refuses bad values', () => {
    const f = parseRelFilter(new URLSearchParams('rel=x,sim&rmin=7&hops=5&scope=planet&doc=../etc'))
    expect(f.kinds).toEqual(['sim'])
    expect(f.rmin).toBe(1)
    expect(f.hops).toBe(1)
    expect(f.scope).toBe('all')
    expect(f.focusDoc).toBeNull()
  })
})
