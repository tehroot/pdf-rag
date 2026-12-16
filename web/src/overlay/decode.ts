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
 * One RGBA pixel per square. Color goes from red (weak) to yellow (strong); the alpha grows
 * with the value, so weak squares stay almost transparent (same ramp as the P0 check).
 */
export function toRgba(values: Uint8Array): Uint8ClampedArray {
  const px = new Uint8ClampedArray(values.length * 4)
  for (let i = 0; i < values.length; i++) {
    const u = values[i] ?? 0
    if (u === 0) continue
    const v = (u - 1) / 254
    px[i * 4] = 255
    px[i * 4 + 1] = Math.round(v * 255)
    px[i * 4 + 2] = 0
    px[i * 4 + 3] = Math.round(40 + Math.pow(v, 1.5) * 170)
  }
  return px
}
