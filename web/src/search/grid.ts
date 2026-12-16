export const MIN_CARD = 180
export const GAP = 16

/** Cards per grid row for a container width (cards at least MIN_CARD wide). */
export function columnsFor(width: number, min = MIN_CARD, gap = GAP): number {
  return Math.max(1, Math.floor((width + gap) / (min + gap)))
}
