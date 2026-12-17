/**
 * The page-type filter of the map (plan page-type-v1 §6.3), on the field v1 of CMPT:
 * bits 0-3 the primary type, bits 5-15 flags (bit 11 equations, bit 15 bad text layer).
 *
 * URL (U1): pt=<codes>, a comma list. A number is a primary type code; `f<bit>` is a flag.
 * Example: pt=4,5,f11 = code or tables pages, with the flag equations.
 *
 * Matching: any of the chosen primary types (OR), and any of the chosen flags (OR); both
 * groups must pass when both have a choice. No choice = no filter.
 */

export interface PageTypeFilter {
  /** primary type codes, ascending */
  types: number[]
  /** flag bits, ascending */
  flags: number[]
}

export const PRIMARY_MASK = 0xf
/** The flag chips of the panel: equations, bad text layer. */
export const FLAG_CHIPS = [11, 15]

export const primaryOf = (field: number): number => field & PRIMARY_MASK

/** The flag bits (5-15) set in a field, ascending. */
export function flagsOf(field: number): number[] {
  const out: number[] = []
  for (let b = 5; b < 16; b++) if ((field >> b) & 1) out.push(b)
  return out
}

/** The filter of the URL, or null (no pt=, or no valid code in it). */
export function parsePageTypeFilter(params: URLSearchParams): PageTypeFilter | null {
  const raw = params.get('pt')
  if (raw == null) return null
  const types = new Set<number>()
  const flags = new Set<number>()
  for (const part of raw.split(',')) {
    const s = part.trim()
    const flag = /^f(\d+)$/.exec(s)
    if (flag) {
      const b = Number(flag[1])
      if (b >= 5 && b <= 15) flags.add(b)
    } else if (/^\d+$/.test(s)) {
      const t = Number(s)
      if (t <= PRIMARY_MASK) types.add(t)
    }
  }
  if (types.size === 0 && flags.size === 0) return null
  const asc = (a: number, b: number) => a - b
  return { types: [...types].sort(asc), flags: [...flags].sort(asc) }
}

export function serializePageTypeFilter(f: PageTypeFilter): string {
  return [...f.types.map(String), ...f.flags.map((b) => `f${b}`)].join(',')
}

/** The params with this filter (or none); other params stay. An empty filter removes pt=. */
export function withPageTypeFilter(params: URLSearchParams, f: PageTypeFilter | null): URLSearchParams {
  const next = new URLSearchParams(params)
  next.delete('pt')
  if (f && (f.types.length > 0 || f.flags.length > 0)) next.set('pt', serializePageTypeFilter(f))
  return next
}

/** A test of one field against the filter (bit masks: it runs once per dot). */
export function pageTypeMatcher(f: PageTypeFilter): (field: number) => boolean {
  const typeMask = f.types.reduce((m, t) => m | (1 << t), 0)
  const flagMask = f.flags.reduce((m, b) => m | (1 << b), 0)
  return (field) =>
    (typeMask === 0 || ((typeMask >> (field & PRIMARY_MASK)) & 1) === 1) &&
    (flagMask === 0 || (field & flagMask) !== 0)
}

/** The filter with one primary type or flag switched on or off. */
export function toggle(f: PageTypeFilter | null, kind: 'type' | 'flag', code: number): PageTypeFilter {
  const cur = f ?? { types: [], flags: [] }
  const list = kind === 'type' ? cur.types : cur.flags
  const next = list.includes(code) ? list.filter((x) => x !== code) : [...list, code].sort((a, b) => a - b)
  return kind === 'type' ? { ...cur, types: next } : { ...cur, flags: next }
}
