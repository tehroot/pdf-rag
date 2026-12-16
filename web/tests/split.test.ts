import { describe, expect, it } from 'vitest'
import { clampRatio, RATIO_MAX, RATIO_MIN, ratioFromKey, ratioFromPointer } from '../src/search/split'

describe('result/map split', () => {
  it('keeps both panes usable: the ratio stays in [0.2, 0.8]', () => {
    expect(clampRatio(0)).toBe(RATIO_MIN)
    expect(clampRatio(1)).toBe(RATIO_MAX)
    expect(clampRatio(Number.NaN)).toBe(0.5)
  })

  it('follows the pointer inside the page box', () => {
    expect(ratioFromPointer(300, 100, 800)).toBeCloseTo(0.25)
    expect(ratioFromPointer(5000, 100, 800)).toBe(RATIO_MAX)
    expect(ratioFromPointer(50, 100, 0)).toBe(0.5)
  })

  it('arrow keys step by 5 %, Home / End go to the ends, other keys do nothing', () => {
    expect(ratioFromKey(0.5, 'ArrowLeft')).toBeCloseTo(0.45)
    expect(ratioFromKey(0.5, 'ArrowRight')).toBeCloseTo(0.55)
    expect(ratioFromKey(0.5, 'Home')).toBe(RATIO_MIN)
    expect(ratioFromKey(0.5, 'End')).toBe(RATIO_MAX)
    expect(ratioFromKey(0.5, 'a')).toBeNull()
  })
})
