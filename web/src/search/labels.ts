import type { Hit } from '../api/types'

/** The match strength a reader sees (from `confidence`; the raw fusion score has no meaning to a reader). */
export function matchLabel(confidence: Hit['confidence']): string | null {
  return confidence === 'high'
    ? 'Strong match'
    : confidence === 'medium'
      ? 'Good match'
      : confidence === 'low'
        ? 'Weak match'
        : null
}

export function hitName(hit: Hit): string {
  return hit.title ?? hit.accession ?? 'Untitled document'
}
