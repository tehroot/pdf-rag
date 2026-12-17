import type { OwnerTopic } from './ownerData'

/**
 * Heat colors per topic (corpus-map §3.3, H1): lift (default) or absolute heat. A topic with
 * fewer sessions than the minimum counts as "no heat": a lift from 1–2 sessions is chance
 * (corpus-map §3.3 risk), so the owner can hide it.
 */
export type HeatMode = 'lift' | 'absolute'
type Rgb = [number, number, number]

/** Lift bands: the edges of the public export (corpus-map §3.5): 0.5, 2, 5. */
export const LIFT_BANDS: { below: number; rgb: Rgb; label: string }[] = [
  { below: 0.5, rgb: [125, 185, 235], label: 'below 0.5' },
  { below: 2, rgb: [29, 95, 184], label: '0.5 to 2' },
  { below: 5, rgb: [224, 150, 30], label: '2 to 5' },
  { below: Infinity, rgb: [200, 50, 45], label: '5 or more' },
]

/** Absolute heat: a sequential ramp, light (little) to dark red (most), on √(share / max share). */
export const RAMP: Rgb[] = [
  [254, 224, 139],
  [253, 174, 97],
  [244, 109, 67],
  [215, 48, 39],
  [140, 20, 30],
]

export const COLD: [number, number, number, number] = [150, 156, 166, 28]
export const ALPHA_HOT = 235

export function liftRgb(lift: number): Rgb {
  return (LIFT_BANDS.find((b) => lift < b.below) ?? LIFT_BANDS[LIFT_BANDS.length - 1]!).rgb
}

export function rampRgb(t: number): Rgb {
  const x = Math.min(1, Math.max(0, t)) * (RAMP.length - 1)
  const i = Math.min(RAMP.length - 2, Math.floor(x))
  const f = x - i
  const a = RAMP[i]!
  const b = RAMP[i + 1]!
  return [0, 1, 2].map((k) => Math.round(a[k]! + (b[k]! - a[k]!) * f)) as Rgb
}

/** true: the topic counts as hot under the session minimum. */
export const isHot = (t: OwnerTopic, minSessions: number) => t.heat > 0 && t.sessions >= minSessions

/** RGBA per topic id (length 4 × number of topics). Topic ids are 0..n-1 (meta.json). */
export function topicPalette(topics: OwnerTopic[], mode: HeatMode, minSessions: number): Uint8Array {
  const n = topics.reduce((m, t) => Math.max(m, t.id + 1), 0)
  const out = new Uint8Array(n * 4)
  for (let i = 0; i < n; i++) out.set(COLD, i * 4)
  const hot = topics.filter((t) => isHot(t, minSessions))
  const maxShare = hot.reduce((m, t) => Math.max(m, t.share), 0) || 1
  for (const t of hot) {
    const rgb = mode === 'lift' ? liftRgb(t.lift) : rampRgb(Math.sqrt(t.share / maxShare))
    out.set([...rgb, ALPHA_HOT], t.id * 4)
  }
  return out
}

/** RGBA per dot from the topic palette; a topic outside the palette is cold. */
export function dotRgba(dotTopics: Uint16Array, palette: Uint8Array): Uint8Array {
  const out = new Uint8Array(dotTopics.length * 4)
  for (let i = 0; i < dotTopics.length; i++) {
    const t = dotTopics[i] ?? 0
    if (t * 4 + 3 < palette.length) out.set(palette.subarray(t * 4, t * 4 + 4), i * 4)
    else out.set(COLD, i * 4)
  }
  return out
}

/** Dot radius in pixels: hot topics larger. */
export function dotRadius(dotTopics: Uint16Array, palette: Uint8Array): Float32Array {
  const out = new Float32Array(dotTopics.length)
  for (let i = 0; i < dotTopics.length; i++) {
    const t = dotTopics[i] ?? 0
    out[i] = (palette[t * 4 + 3] ?? 0) === ALPHA_HOT ? 3 : 2
  }
  return out
}
