/**
 * Overlay values (contract `Overlay`): h × w bytes, row-major, base64.
 * 0 = no color (ink mask, or at or below scale.min); 1–255 = linear from scale.min to scale.max.
 */
export function decodeValues(base64: string, h: number, w: number): Uint8Array {
  const bin = atob(base64)
  if (bin.length !== h * w) throw new Error(`overlay has ${bin.length} values, expected ${h} × ${w}`)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

/**
 * The color ramp, weak → strong: orange → red → dark crimson (ColorBrewer YlOrRd, upper part).
 * Darker means stronger, which reads well on white paper; the page view multiplies the layer
 * onto the page, so the black text stays black.
 */
const RAMP: [number, number, number][] = [
  [253, 141, 60],
  [227, 26, 28],
  [128, 0, 38],
]

/** Lowest and highest alpha of a colored square: a weak square must still be visible. */
export const ALPHA_MIN = 120
export const ALPHA_MAX = 235

export function rampRgb(v: number): [number, number, number] {
  const t = Math.min(1, Math.max(0, v)) * (RAMP.length - 1)
  const i = Math.min(RAMP.length - 2, Math.floor(t))
  const f = t - i
  const a = RAMP[i] as [number, number, number]
  const b = RAMP[i + 1] as [number, number, number]
  return [0, 1, 2].map((k) => Math.round((a[k] ?? 0) + ((b[k] ?? 0) - (a[k] ?? 0)) * f)) as [
    number,
    number,
    number,
  ]
}

/** One RGBA pixel per square; 0 stays transparent. */
export function toRgba(values: Uint8Array): Uint8ClampedArray {
  const px = new Uint8ClampedArray(values.length * 4)
  for (let i = 0; i < values.length; i++) {
    const u = values[i] ?? 0
    if (u === 0) continue
    const v = (u - 1) / 254
    const [r, g, b] = rampRgb(v)
    px[i * 4] = r
    px[i * 4 + 1] = g
    px[i * 4 + 2] = b
    px[i * 4 + 3] = Math.round(ALPHA_MIN + v * (ALPHA_MAX - ALPHA_MIN))
  }
  return px
}
