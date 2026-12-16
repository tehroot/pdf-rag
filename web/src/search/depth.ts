/**
 * Result depth (public-search-v2 §2a): the number of results, `top_k` in the request, `k` in
 * the URL. The contract allows 1–100 (draft 6, P5 step 5b); the control offers five values.
 */
export const DEPTHS = [5, 10, 25, 50, 100] as const
export const DEPTH_MAX = 100
export const DEPTH_DEFAULT = 5

/** The values the control offers. */
export const depthChoices = (): number[] => DEPTHS.filter((d) => d <= DEPTH_MAX)

/** `k` from the URL: one of the offered values, else the largest offered value below it, else 5. */
export function parseDepth(raw: string | null): number {
  const n = Number(raw)
  if (raw == null || !Number.isInteger(n)) return DEPTH_DEFAULT
  const ok = depthChoices().filter((d) => d <= n)
  return ok.length ? (ok[ok.length - 1] as number) : DEPTH_DEFAULT
}
