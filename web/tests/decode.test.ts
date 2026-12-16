import { describe, expect, it } from 'vitest'
import overlay from '../e2e/fixtures/overlay.json'
import { decodeValues, toRgba } from '../src/overlay/decode'

describe('overlay decode (O1e)', () => {
  it('decodes h × w bytes, row-major', () => {
    const v = decodeValues(overlay.values, overlay.h, overlay.w)
    expect(v).toHaveLength(overlay.h * overlay.w)
    expect(v[7]).toBe(255)
    expect(v[20]).toBe(1)
    expect(v[0]).toBe(0)
  })

  it('refuses a value count that does not fit h × w', () => {
    expect(() => decodeValues(overlay.values, overlay.h + 1, overlay.w)).toThrow(/expected/)
  })

  it('0 is transparent; the color and the alpha grow with the value', () => {
    const px = toRgba(new Uint8Array([0, 1, 128, 255]))
    expect(Array.from(px.slice(0, 4))).toEqual([0, 0, 0, 0])
    const [, g1, , a1] = Array.from(px.slice(4, 8))
    const [, g2, , a2] = Array.from(px.slice(8, 12))
    const [r3, g3, b3, a3] = Array.from(px.slice(12, 16))
    expect(g1).toBe(0)
    expect(g2).toBeGreaterThan(g1 ?? 0)
    expect(a2).toBeGreaterThan(a1 ?? 0)
    expect([r3, g3, b3, a3]).toEqual([255, 255, 0, 210])
  })
})
