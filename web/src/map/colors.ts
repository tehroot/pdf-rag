/**
 * Dot colors by topic. About 1,000 topics cannot each get a distinct named color; the golden
 * angle spreads the hues so that neighbor ids differ. When a search has hits, the topics of the
 * hits keep their color and the rest fade (L4: the hit topics stand out).
 */
export function topicRgb(topic: number): [number, number, number] {
  const h = (topic * 137.508) % 360
  return hslToRgb(h, 0.55, 0.5)
}

export function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  const c = (1 - Math.abs(2 * l - 1)) * s
  const hp = h / 60
  const x = c * (1 - Math.abs((hp % 2) - 1))
  const [r, g, b] =
    hp < 1
      ? [c, x, 0]
      : hp < 2
        ? [x, c, 0]
        : hp < 3
          ? [0, c, x]
          : hp < 4
            ? [0, x, c]
            : hp < 5
              ? [x, 0, c]
              : [c, 0, x]
  const m = l - c / 2
  return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)]
}

/** Dot alpha: no hits, normal; with hits, the hit topics at full alpha and the rest faint. */
export const ALPHA_NORMAL = 220
export const ALPHA_HIT = 255
export const ALPHA_OTHER = 35

/**
 * The page-type filter (plan page-type-v1 §6.3): true = the page of this page index passes.
 * A page that fails is drawn faint (the alpha of the topic filter), never removed.
 */
export type PageFilter = (pageIndex: number) => boolean

/**
 * A dot stands out when it passes every active filter: the hit and chosen topics, and the
 * page-type filter (both must pass). No active filter: all dots normal.
 */
function emphasis(
  topics: Uint16Array,
  hitTopics: ReadonlySet<number>,
  pageIndex: Uint32Array | undefined,
  pageFilter: PageFilter | null | undefined,
): (i: number) => boolean | null {
  const anyHits = hitTopics.size > 0
  const pf = pageFilter && pageIndex ? pageFilter : null
  if (!anyHits && !pf) return () => null
  return (i) => (!anyHits || hitTopics.has(topics[i] ?? 0)) && (!pf || pf(pageIndex?.[i] ?? -1))
}

/** RGBA per dot. */
export function dotColors(
  topics: Uint16Array,
  hitTopics: ReadonlySet<number>,
  pageIndex?: Uint32Array,
  pageFilter?: PageFilter | null,
): Uint8Array {
  const out = new Uint8Array(topics.length * 4)
  const em = emphasis(topics, hitTopics, pageIndex, pageFilter)
  for (let i = 0; i < topics.length; i++) {
    const [r, g, b] = topicRgb(topics[i] ?? 0)
    const e = em(i)
    out[i * 4] = r
    out[i * 4 + 1] = g
    out[i * 4 + 2] = b
    out[i * 4 + 3] = e == null ? ALPHA_NORMAL : e ? ALPHA_HIT : ALPHA_OTHER
  }
  return out
}

/** Dot radius in pixels: the dots that stand out (hit topics, the filters) are larger (L4). */
export function dotRadii(
  topics: Uint16Array,
  hitTopics: ReadonlySet<number>,
  pageIndex?: Uint32Array,
  pageFilter?: PageFilter | null,
): Float32Array {
  const out = new Float32Array(topics.length)
  const em = emphasis(topics, hitTopics, pageIndex, pageFilter)
  for (let i = 0; i < topics.length; i++) out[i] = em(i) ? 3.5 : 2.5
  return out
}

/**
 * Document focus (M7): the pages in the focus set keep their topic color at full alpha; all
 * other dots fade, whatever their topic.
 */
export function applyFocus(
  colors: Uint8Array,
  pageIndex: Uint32Array,
  focus: ReadonlySet<number>,
): Uint8Array {
  for (let i = 0; i < pageIndex.length; i++) colors[i * 4 + 3] = focus.has(pageIndex[i] ?? -1) ? 255 : 25
  return colors
}
