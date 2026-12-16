import { describe, expect, it } from 'vitest'
import overlay from '../e2e/fixtures/overlay.json'
import { ALPHA_MAX, ALPHA_MIN, decodeValues, rampRgb, toRgba } from '../src/overlay/decode'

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

  it('0 is transparent; stronger squares are darker and more opaque', () => {
    const px = toRgba(new Uint8Array([0, 1, 128, 255]))
    expect(Array.from(px.slice(0, 4))).toEqual([0, 0, 0, 0])
    const weak = Array.from(px.slice(4, 8))
    const mid = Array.from(px.slice(8, 12))
    const strong = Array.from(px.slice(12, 16))
    expect(weak).toEqual([253, 141, 60, ALPHA_MIN])
    expect(strong).toEqual([128, 0, 38, ALPHA_MAX])
    const lum = (p: number[]) => 0.299 * (p[0] ?? 0) + 0.587 * (p[1] ?? 0) + 0.114 * (p[2] ?? 0)
    expect(lum(weak)).toBeGreaterThan(lum(mid))
    expect(lum(mid)).toBeGreaterThan(lum(strong))
    expect(mid[3]).toBeGreaterThan(ALPHA_MIN)
  })

  it('the weakest colored square is still clearly visible', () => {
    expect(ALPHA_MIN).toBeGreaterThanOrEqual(110)
    expect(rampRgb(0)).toEqual([253, 141, 60])
  })
})
