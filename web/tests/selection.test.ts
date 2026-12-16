import { describe, expect, it } from 'vitest'
import { topicLabel, type MapMeta } from '../src/map/data'
import { hasSelection, parseSelection, withSelection } from '../src/map/selection'

describe('map selection in the URL', () => {
  it('round-trips a page selection and a hit selection; other params stay', () => {
    const base = new URLSearchParams('q=radar&view=grid')
    const page = withSelection(base, { kind: 'page', pageIndex: 489, x: 0.6, y: 0.35, topic: 5 })
    expect(page.get('q')).toBe('radar')
    expect(page.get('sel')).toBe('489_0.60000_0.35000_5')
    expect(parseSelection(page)).toEqual({ kind: 'page', pageIndex: 489, x: 0.6, y: 0.35, topic: 5 })
    const hit = withSelection(page, { kind: 'hit', rank: 3 })
    expect(hit.has('sel')).toBe(false)
    expect(parseSelection(hit)).toEqual({ kind: 'hit', rank: 3 })
    expect(hasSelection(withSelection(hit, null))).toBe(false)
  })

  it('ignores bad values', () => {
    for (const q of [
      'sel=x',
      'sel=1_2_0.5_3',
      'sel=-1_0.1_0.1_0',
      'sel=1_0.1_0.1',
      'hit=0',
      'hit=2.5',
      'hit=a',
    ]) {
      expect(parseSelection(new URLSearchParams(q)), q).toBeNull()
    }
  })
})

describe('topic labels', () => {
  const meta = {
    generation: 'g',
    tiles: { zmax: 1, cap: 1 },
    pages: { per_shard: 4096, shards: 1 },
    topics: [
      {
        id: 0,
        region: 0,
        size: 1,
        terms: ['kalman', 'filter', 'navigation', 'inertial', 'error'],
        center: null,
      },
      { id: 1, region: 0, size: 335, terms: [], center: null },
      { id: 2, region: 0, size: 3, terms: [' ', ''], center: null },
    ],
  } satisfies MapMeta

  it('shows the first four terms', () => {
    expect(topicLabel(meta, 0)).toBe('kalman, filter, navigation, inertial')
  })

  it('a topic without terms reads "no text", never an empty label', () => {
    expect(topicLabel(meta, 1)).toBe('no text')
    expect(topicLabel(meta, 2)).toBe('no text')
    expect(topicLabel(meta, 99)).toBe('no text')
    expect(topicLabel(undefined, 0)).toBe('no text')
  })
})
