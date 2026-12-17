import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ALPHA_HIT, ALPHA_NORMAL, ALPHA_OTHER, dotColors, dotRadii } from '../src/map/colors'
import { pageTypeVersionOk, parseNames, parseRelations, topicLabel, type MapMeta } from '../src/map/data'
import { contrast, hexRgb, NAME_COLORS, nameSize, placeLabels, typeSwatch } from '../src/map/labels'
import {
  flagsOf,
  pageTypeMatcher,
  parsePageTypeFilter,
  primaryOf,
  serializePageTypeFilter,
  toggle,
  withPageTypeFilter,
} from '../src/map/pageTypeFilter'
import { pageTypeLine, scoreRows } from '../src/map/selection'

const t0 = (name: string): unknown =>
  JSON.parse(readFileSync(new URL(`../e2e/fixtures/map/t0/${name}`, import.meta.url), 'utf8'))
const names = parseNames(t0('names.json'))
const meta = t0('meta.json') as MapMeta

const CODE = 4
const TABLES_FLAG = 1 << 8
const EQ = 1 << 11
const BAD = 1 << 15

describe('page-type filter URL (pt=)', () => {
  const p = (s: string) => parsePageTypeFilter(new URLSearchParams(s))

  it('parses primary codes and f<bit> flags, sorted and once each; junk is left out', () => {
    expect(p('pt=5,4,f15,4,f11')).toEqual({ types: [4, 5], flags: [11, 15] })
    expect(p('pt=x,16,f3,f16,-1,4')).toEqual({ types: [4], flags: [] })
    expect(p('pt=')).toBeNull()
    expect(p('pt=junk')).toBeNull()
    expect(p('q=x')).toBeNull()
  })

  it('serializes back, keeps the other params, and an empty filter removes pt=', () => {
    const f = { types: [4, 5], flags: [11] }
    expect(serializePageTypeFilter(f)).toBe('4,5,f11')
    const next = withPageTypeFilter(new URLSearchParams('q=radar&pt=1'), f)
    expect(next.get('q')).toBe('radar')
    expect(next.get('pt')).toBe('4,5,f11')
    expect(parsePageTypeFilter(next)).toEqual(f)
    expect(withPageTypeFilter(next, { types: [], flags: [] }).has('pt')).toBe(false)
    expect(withPageTypeFilter(next, null).has('pt')).toBe(false)
  })

  it('toggles a type or a flag on and off', () => {
    const a = toggle(null, 'type', 4)
    expect(a).toEqual({ types: [4], flags: [] })
    const b = toggle(toggle(a, 'type', 2), 'flag', 15)
    expect(b).toEqual({ types: [2, 4], flags: [15] })
    expect(toggle(b, 'type', 4)).toEqual({ types: [2], flags: [15] })
  })
})

describe('page-type match (field v1)', () => {
  it('reads the primary type in bits 0-3 and the flags above', () => {
    expect(primaryOf(CODE | TABLES_FLAG | BAD)).toBe(4)
    expect(flagsOf(CODE | TABLES_FLAG | BAD)).toEqual([8, 15])
    expect(flagsOf(1)).toEqual([])
  })

  it('any chosen type (OR), any chosen flag (OR), and both groups when both are set', () => {
    const types = pageTypeMatcher({ types: [4, 5], flags: [] })
    expect([CODE, 5, 1, CODE | EQ].map(types)).toEqual([true, true, false, true])
    const flags = pageTypeMatcher({ types: [], flags: [11, 15] })
    expect([1 | EQ, CODE | BAD, CODE | TABLES_FLAG].map(flags)).toEqual([true, true, false])
    const both = pageTypeMatcher({ types: [1], flags: [11] })
    expect([1 | EQ, 1, CODE | EQ].map(both)).toEqual([true, false, false])
  })
})

describe('dot colors with the page-type filter', () => {
  const topics = new Uint16Array([5, 6, 5, 6])
  const pageIndex = new Uint32Array([10, 11, 12, 13])
  const pass = (i: number) => i === 10 || i === 11

  it('a page that fails the filter is faint, never removed; no filter = normal', () => {
    const c = dotColors(topics, new Set(), pageIndex, pass)
    expect([c[3], c[7], c[11], c[15]]).toEqual([ALPHA_HIT, ALPHA_HIT, ALPHA_OTHER, ALPHA_OTHER])
    expect(dotColors(topics, new Set(), pageIndex, null)[3]).toBe(ALPHA_NORMAL)
    expect(Array.from(dotRadii(topics, new Set(), pageIndex, pass))).toEqual([3.5, 3.5, 2.5, 2.5])
  })

  it('with the topic filter: both must pass', () => {
    const c = dotColors(topics, new Set([5]), pageIndex, pass)
    expect([c[3], c[7], c[11], c[15]]).toEqual([ALPHA_HIT, ALPHA_OTHER, ALPHA_OTHER, ALPHA_OTHER])
    expect(Array.from(dotRadii(topics, new Set([5]), pageIndex, pass))).toEqual([3.5, 2.5, 2.5, 2.5])
    // without the page filter the topic filter alone decides (as before)
    const d = dotColors(topics, new Set([5]))
    expect([d[3], d[7], d[11]]).toEqual([ALPHA_HIT, ALPHA_OTHER, ALPHA_HIT])
  })
})

describe('names.json', () => {
  it('topicLabel uses the names.json topic name, else the old terms', () => {
    // the name is subject terms only; the label adds the type in words
    expect(names.topics[4]).toMatchObject({ name: 'hardware, logic, timing', type: 'code' })
    expect(topicLabel(meta, 4, names)).toBe('hardware, logic, timing · code')
    expect(topicLabel(meta, 1, names)).toBe('radar, aperture') // a subject area: no type
    expect(topicLabel(meta, 7, names)).toBe('forms / front matter') // the type is the name
    expect(topicLabel(meta, 4, null)).toBe('fpga, pipeline')
    expect(topicLabel(meta, 4)).toBe('fpga, pipeline')
    expect(topicLabel(meta, 99, names)).toBe('no text')
  })

  it('refuses a file that is not cmnames v1', () => {
    expect(() => parseNames({ format: 'cmnames', version: 2 })).toThrow(/cmnames v1/)
    expect(() => parseNames({ format: 'cmnames', version: 1 })).toThrow(/missing/)
  })

  it('an unknown type-list version turns the page types off and logs once', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const files = parseRelations(t0('relations.json'))!.files
    expect(pageTypeVersionOk('t0', files, names)).toBe(true)
    const v2 = { ...files, pagetypes: { ...files.pagetypes!, typeVersion: 2 } }
    expect(pageTypeVersionOk('tv2', v2)).toBe(false)
    expect(pageTypeVersionOk('tv2', v2)).toBe(false)
    expect(pageTypeVersionOk('tv3', files, { ...names, page_type_version: 3 })).toBe(false)
    expect(warn).toHaveBeenCalledTimes(2)
  })

  afterEach(() => vi.restoreAllMocks())
})

describe('the selection card of a page', () => {
  const field = CODE | TABLES_FLAG | BAD
  const scores = [10, 5, 3, 232, 20, 102, 8, 4, 2, 1, 150, 40].map((b) => b / 255)

  it('names the primary type and the flags', () => {
    expect(pageTypeLine(names, field)).toBe('Page type: code · flags: tables, bad text layer')
    expect(pageTypeLine(names, 1)).toBe('Page type: subject text')
  })

  it('gives 12 score rows in score_order, the primary type and the flags marked', () => {
    const rows = scoreRows(names, field, scores)
    expect(rows.map((r) => r.name)).toEqual(names.score_order)
    expect(rows.filter((r) => r.mark === 'primary type').map((r) => r.name)).toEqual(['code'])
    expect(rows.filter((r) => r.mark === 'flag').map((r) => r.name)).toEqual(['tables', 'bad text layer'])
    expect(rows[3]?.value).toBeCloseTo(232 / 255)
    expect(rows[3]?.color).toBe(names.types[4]?.color)
    expect(scoreRows({ ...names, score_order: ['a'] }, field, scores)).toEqual([])
  })
})

describe('names on the map', () => {
  const l = (text: string, x: number, weight: number, y = 0.5) => ({ text, x, y, weight, swatch: null })

  it('leaves out a name that overlaps a larger one; zoom in and both fit', () => {
    const a = l('a long region name', 0.5, 100)
    const b = l('another name', 0.52, 10)
    expect(placeLabels([b, a], 0, 13).map((x) => x.text)).toEqual([a.text])
    expect(placeLabels([b, a], 4, 13).map((x) => x.text)).toEqual([a.text, b.text])
    expect(placeLabels([l('', 0.1, 5)], 0, 13)).toEqual([])
  })

  it('the overlap test uses the size: larger text needs more room', () => {
    const a = l('radar, aperture', 0.3, 100)
    const b = l('kalman, navigation', 0.6, 10)
    expect(placeLabels([a, b], 0, 10)).toHaveLength(2)
    expect(placeLabels([a, b], 0, 20)).toHaveLength(1)
    // the swatch takes 14 px more
    const sw = { ...b, x: 0.52734, swatch: [0, 0, 0] as [number, number, number] }
    expect(placeLabels([a, { ...b, x: 0.52734 }], 0, 10)).toHaveLength(2)
    expect(placeLabels([a, sw], 0, 10)).toHaveLength(1)
  })

  it('an identical name shows once, on the largest region in the view', () => {
    const big = l('forms / front matter', 0.1, 300, 0.1)
    const mid = l('forms / front matter', 0.9, 200, 0.9)
    const small = l('forms / front matter', 0.5, 100, 0.5)
    expect(placeLabels([small, big, mid], 2, 12).map((x) => x.weight)).toEqual([300])
    // the largest one is out of the view: the largest visible one shows
    const view = { x0: 0.4, y0: 0.4, x1: 1, y1: 1 }
    expect(placeLabels([small, big, mid], 2, 12, view).map((x) => x.weight)).toEqual([200])
  })

  it('the names grow with the zoom, between a minimum and a maximum size', () => {
    expect(nameSize('regions', 0)).toBe(12)
    expect(nameSize('regions', 0.5)).toBeCloseTo(12 * Math.SQRT2)
    expect(nameSize('regions', 1.9)).toBe(20)
    expect(nameSize('regions', -3)).toBe(10)
    expect(nameSize('topics', 2)).toBe(12)
    expect(nameSize('topics', 2.5)).toBeCloseTo(12 * Math.SQRT2)
    expect(nameSize('topics', 8)).toBe(18)
    for (const z of [0, 0.3, 0.7, 1.2])
      expect(nameSize('regions', z + 0.1)).toBeGreaterThanOrEqual(nameSize('regions', z))
  })

  it('the swatch colour: the first type; the figure kinds take the colour of "figure"; none for a subject area', () => {
    const color = (name: string) => hexRgb(names.types.find((t) => t.name === name)!.color)
    expect(typeSwatch('code', names)).toEqual(color('code'))
    expect(typeSwatch('code / tables', names)).toEqual(color('code'))
    expect(typeSwatch('tables / photos / figures', names)).toEqual(color('tables'))
    expect(typeSwatch('plots', names)).toEqual(color('figure'))
    expect(typeSwatch('circuits / diagrams', names)).toEqual(color('figure'))
    expect(typeSwatch('photos / figures / code', names)).toEqual(color('figure'))
    expect(typeSwatch('forms / front matter', names)).toEqual(color('forms / front matter'))
    expect(typeSwatch('forms / front matter / references', names)).toEqual(color('forms / front matter'))
    expect(typeSwatch(null, names)).toBeNull()
    expect(typeSwatch('no such type', names)).toBeNull()
    expect(color('figure')).toEqual([0x00, 0x72, 0xb2])
  })

  it('the name colours are the theme tokens (text on the map background) and have contrast in both schemes', () => {
    const css = readFileSync(new URL('../src/app/tokens.css', import.meta.url), 'utf8')
    const [light, dark] = css.split('prefers-color-scheme: dark') as [string, string]
    const token = (part: string, name: string) =>
      hexRgb(new RegExp(`--${name}:\\s*(#[0-9a-f]{6})`, 'i').exec(part)![1]!)
    expect(NAME_COLORS.light).toEqual({ text: token(light, 'text'), halo: token(light, 'bg-sunk') })
    expect(NAME_COLORS.dark).toEqual({ text: token(dark, 'text'), halo: token(dark, 'bg-sunk') })
    for (const s of [NAME_COLORS.light, NAME_COLORS.dark]) expect(contrast(s.text, s.halo)).toBeGreaterThan(7)
    // dark text on the dark map would fail: the reason for the scheme switch
    expect(contrast(NAME_COLORS.light.text, NAME_COLORS.dark.halo)).toBeLessThan(1.5)
  })
})
