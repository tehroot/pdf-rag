import { describe, expect, it } from 'vitest'
import type { SearchResponse } from '../src/api/types'
import search from '../e2e/fixtures/search.json'
import searchMap from '../e2e/fixtures/search-map.json'
import { dotColors, dotRadii, topicRgb } from '../src/map/colors'
import { pickGeneration } from '../src/map/data'
import { drawOrder, marksOf, numberedMarks } from '../src/map/marks'
import { fitView, WORLD } from '../src/map/view'

describe('map generation (L3)', () => {
  it('draws the live generation before a search, and the response generation after one', () => {
    expect(pickGeneration('g1', undefined)).toBe('g1')
    expect(pickGeneration('g1', null)).toBe('g1')
    expect(pickGeneration('g1', 'g2')).toBe('g2')
    expect(pickGeneration(null, null)).toBeNull()
  })

  it('makes marks only when the response generation is the drawn one', () => {
    const r = searchMap as SearchResponse
    expect(marksOf(r, 't0').map((m) => m.rank)).toEqual([1, 2, 3])
    expect(marksOf(r, 'g1')).toEqual([])
    expect(marksOf(search as SearchResponse, 't0')).toEqual([])
    expect(marksOf(undefined, 't0')).toEqual([])
  })
})

describe('numbered marks (depth 25–100)', () => {
  const m = (rank: number) => ({ rank, x: 0, y: 0, topic: 0 })
  const marks = [1, 2, 10, 11, 57, 100].map(m)
  it('numbers ranks 1–10 and the active hit only', () => {
    expect(numberedMarks(marks, null).map((x) => x.rank)).toEqual([1, 2, 10])
    expect(numberedMarks(marks, 57).map((x) => x.rank)).toEqual([1, 2, 10, 57])
    expect(numberedMarks(marks, 2).map((x) => x.rank)).toEqual([1, 2, 10])
  })

  it('draws the plain marks first and rank 1 last (on top); the active hit over all', () => {
    expect(drawOrder(marks, null).map((x) => x.rank)).toEqual([100, 57, 11, 10, 2, 1])
    expect(drawOrder(marks, 57).map((x) => x.rank)).toEqual([100, 11, 10, 2, 1, 57])
    expect(drawOrder(marks, 2).map((x) => x.rank)).toEqual([100, 57, 11, 10, 1, 2])
    expect(marks.map((x) => x.rank)).toEqual([1, 2, 10, 11, 57, 100]) // the input is not changed
  })
})

describe('fit to marks (L4)', () => {
  it('centers on the marks and keeps them inside the view', () => {
    const v = fitView(
      [
        { rank: 1, x: 0.3, y: 0.4, topic: 0 },
        { rank: 2, x: 0.6, y: 0.35, topic: 0 },
      ],
      800,
      600,
    )
    const [tx, ty] = v.target as number[]
    expect(tx).toBeCloseTo(0.45 * WORLD)
    expect(ty).toBeCloseTo(0.375 * WORLD)
    const half = 600 / 2 / 2 ** (v.zoom as number)
    expect(0.3 * WORLD).toBeGreaterThan((tx as number) - half)
    expect(0.6 * WORLD).toBeLessThan((tx as number) + half)
  })

  it('shows the whole map without marks', () => {
    const v = fitView([], 512, 512)
    expect(v.target).toEqual([WORLD / 2, WORLD / 2, 0])
    expect(v.zoom).toBe(0)
  })
})

describe('topic colors', () => {
  it('neighbor topics get different hues; non-hit topics fade when there are hits', () => {
    expect(topicRgb(1)).not.toEqual(topicRgb(2))
    const c = dotColors(new Uint16Array([5, 6]), new Set([5]))
    expect(c[3]).toBe(255)
    expect(c[7]).toBe(35)
    expect(dotColors(new Uint16Array([6]), new Set())[3]).toBe(220)
    expect(Array.from(dotRadii(new Uint16Array([5, 6]), new Set([5])))).toEqual([3.5, 2.5])
  })
})

describe('grid columns', () => {
  it('fits as many cards of at least 180 px as the width allows, at least one', async () => {
    const { columnsFor } = await import('../src/search/grid')
    expect(columnsFor(0)).toBe(1)
    expect(columnsFor(179)).toBe(1)
    expect(columnsFor(376)).toBe(2)
    expect(columnsFor(800)).toBe(4)
  })
})
