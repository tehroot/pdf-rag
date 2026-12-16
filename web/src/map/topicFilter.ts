/**
 * The topic interest filter (M7 step 1b): "only highlight the topics that match something I'm
 * interested in". No new data: meta.json topics (terms) and regions.
 *
 * Matching: a topic matches a word when one of its terms has a token that STARTS with the word
 * (case-insensitive, NFKC; tokens split at anything that is not a letter or a digit). Several
 * words: any word (OR), or all words (AND). A topic without terms ("no text") never matches a
 * word; a region can still choose it.
 */
import type { TopicInfo } from './data'

export interface RegionInfo {
  id: number
  size: number
  terms: string[]
  topics: number[]
}

const SPLIT = /[^\p{L}\p{N}]+/u

function norm(s: string): string {
  return s.normalize('NFKC').toLowerCase()
}

/** The words of the interest box: normalized, split, empty parts left out, duplicates once. */
export function interestWords(text: string): string[] {
  return [
    ...new Set(
      norm(text)
        .split(SPLIT)
        .filter((w) => w.length > 0),
    ),
  ]
}

function tokens(terms: string[]): string[] {
  return terms.flatMap((t) => norm(t).split(SPLIT)).filter((w) => w.length > 0)
}

/** The ids of the topics that match the words (any word, or all words), in topic id order. */
export function matchTopics(topics: TopicInfo[], words: string[], all: boolean): number[] {
  if (words.length === 0) return []
  const out: number[] = []
  for (const t of topics) {
    const toks = tokens(t.terms)
    if (toks.length === 0) continue
    const hit = (w: string) => toks.some((k) => k.startsWith(w))
    if (all ? words.every(hit) : words.some(hit)) out.push(t.id)
  }
  return out.sort((a, b) => a - b)
}

/** The candidate topics of the panel: the word matches plus the topics of the chosen region. */
export function candidateTopics(
  topics: TopicInfo[],
  regions: RegionInfo[],
  words: string[],
  all: boolean,
  region: number | null,
): number[] {
  const ids = new Set(matchTopics(topics, words, all))
  const r = region == null ? undefined : regions.find((x) => x.id === region)
  for (const id of r?.topics ?? []) ids.add(id)
  return [...ids].sort((a, b) => a - b)
}

// ---- URL (U1): tq=<words>, tand=1, treg=<region id>, topics=<id,id,...> ------------------------

export interface TopicFilter {
  text: string
  all: boolean
  region: number | null
  /** the chosen topic ids (null = no filter) */
  chosen: number[] | null
}

export function parseTopicFilter(params: URLSearchParams): TopicFilter {
  const reg = Number(params.get('treg'))
  const raw = params.get('topics')
  const chosen =
    raw == null
      ? null
      : [
          ...new Set(
            raw
              .split(',')
              .filter((x) => x.trim() !== '') // an empty "topics=" is "no topic", not topic 0
              .map(Number)
              .filter((n) => Number.isInteger(n) && n >= 0),
          ),
        ].sort((a, b) => a - b)
  return {
    text: params.get('tq') ?? '',
    all: params.get('tand') === '1',
    region: params.has('treg') && Number.isInteger(reg) && reg >= 0 ? reg : null,
    chosen,
  }
}

export function withTopicFilter(params: URLSearchParams, f: TopicFilter): URLSearchParams {
  const next = new URLSearchParams(params)
  for (const k of ['tq', 'tand', 'treg', 'topics']) next.delete(k)
  if (f.text.trim()) next.set('tq', f.text)
  if (f.all) next.set('tand', '1')
  if (f.region != null) next.set('treg', String(f.region))
  if (f.chosen != null) next.set('topics', f.chosen.join(','))
  return next
}
