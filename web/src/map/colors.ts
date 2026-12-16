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

/** RGBA per dot: full alpha for a hit topic (or when there are no hits), faded otherwise. */
export function dotColors(topics: Uint16Array, hitTopics: ReadonlySet<number>): Uint8Array {
  const out = new Uint8Array(topics.length * 4)
  const anyHits = hitTopics.size > 0
  for (let i = 0; i < topics.length; i++) {
    const t = topics[i] ?? 0
    const [r, g, b] = topicRgb(t)
    out[i * 4] = r
    out[i * 4 + 1] = g
    out[i * 4 + 2] = b
    out[i * 4 + 3] = !anyHits || hitTopics.has(t) ? 220 : 45
  }
  return out
}
