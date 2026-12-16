/**
 * The map selection (M7 step 1), in the URL (U1):
 * - a dot: sel=<page index>_<x>_<y>_<topic> (map space; enough for the ring and the topic
 *   label right after a reload, before any page shard loads),
 * - a search mark: hit=<rank>.
 * A click selects; Enter, a double click or the card's button opens (M6, changed by M7).
 */
export type Selection =
  { kind: 'page'; pageIndex: number; x: number; y: number; topic: number } | { kind: 'hit'; rank: number }

export function parseSelection(params: URLSearchParams): Selection | null {
  const sel = params.get('sel')
  if (sel) {
    const [i, x, y, t] = sel.split('_').map(Number)
    if (
      Number.isInteger(i) &&
      (i as number) >= 0 &&
      [x, y].every((v) => Number.isFinite(v) && (v as number) >= 0 && (v as number) <= 1) &&
      Number.isInteger(t) &&
      (t as number) >= 0
    ) {
      return { kind: 'page', pageIndex: i as number, x: x as number, y: y as number, topic: t as number }
    }
  }
  const hit = Number(params.get('hit'))
  if (Number.isInteger(hit) && hit >= 1) return { kind: 'hit', rank: hit }
  return null
}

/** The params with this selection (or none); other params stay. */
export function withSelection(params: URLSearchParams, s: Selection | null): URLSearchParams {
  const next = new URLSearchParams(params)
  next.delete('sel')
  next.delete('hit')
  if (s?.kind === 'page') next.set('sel', `${s.pageIndex}_${s.x.toFixed(5)}_${s.y.toFixed(5)}_${s.topic}`)
  if (s?.kind === 'hit') next.set('hit', String(s.rank))
  return next
}

export function hasSelection(params: URLSearchParams): boolean {
  return params.has('sel') || params.has('hit')
}
