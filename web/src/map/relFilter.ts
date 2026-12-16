/**
 * The Relations filter (M7 step 3, plan §4.5), in the URL (U1):
 * rel=<kinds> (sim, doc, reldoc, topic), rmin=<0..1>, hops=1|2, scope=all|topic|region|hits,
 * doc=<doc_id> (document focus), dups=1 (link the identical pages of the selected page).
 */
export type RelKind = 'sim' | 'doc' | 'reldoc' | 'topic'
export type Scope = 'all' | 'topic' | 'region' | 'hits'

export const REL_KINDS: RelKind[] = ['sim', 'doc', 'reldoc', 'topic']
/** Kinds on when the URL names none: the topic graph waits for a click (it covers the whole map). */
export const DEFAULT_KINDS: RelKind[] = ['sim', 'doc', 'reldoc']
/** Never more lines of kind 1 at once (hops 2 grows fast). */
export const MAX_LINES = 200

export interface RelFilter {
  kinds: RelKind[]
  rmin: number
  hops: 1 | 2
  scope: Scope
  focusDoc: string | null
  dups: boolean
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

export function parseRelFilter(params: URLSearchParams): RelFilter {
  const rel = params.get('rel')
  const kinds = rel == null ? DEFAULT_KINDS : REL_KINDS.filter((k) => rel.split(',').includes(k))
  const rmin = Number(params.get('rmin'))
  const scope = params.get('scope') as Scope | null
  const doc = (params.get('doc') ?? '').toLowerCase()
  return {
    kinds,
    rmin: Number.isFinite(rmin) ? Math.min(1, Math.max(0, rmin)) : 0,
    hops: params.get('hops') === '2' ? 2 : 1,
    scope: scope && ['all', 'topic', 'region', 'hits'].includes(scope) ? scope : 'all',
    focusDoc: UUID.test(doc) ? doc : null,
    dups: params.get('dups') === '1',
  }
}

export function withRelFilter(params: URLSearchParams, f: RelFilter): URLSearchParams {
  const next = new URLSearchParams(params)
  for (const k of ['rel', 'rmin', 'hops', 'scope', 'doc', 'dups']) next.delete(k)
  const sameAsDefault =
    f.kinds.length === DEFAULT_KINDS.length && DEFAULT_KINDS.every((k) => f.kinds.includes(k))
  if (!sameAsDefault) next.set('rel', f.kinds.join(','))
  if (f.rmin > 0) next.set('rmin', String(Math.round(f.rmin * 100) / 100))
  if (f.hops === 2) next.set('hops', '2')
  if (f.scope !== 'all') next.set('scope', f.scope)
  if (f.focusDoc) next.set('doc', f.focusDoc)
  if (f.dups) next.set('dups', '1')
  return next
}
