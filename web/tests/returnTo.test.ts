// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readPageState } from '../src/search/links'
import { clearReturn, pendingReturn, rememberReturn, safeBack, searchPath } from '../src/search/returnTo'

const KEY = 'pdf-rag.return'
const click = { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false }

function at(search: string, y: number) {
  window.history.replaceState(null, '', `/${search}`)
  Object.defineProperty(window, 'scrollY', { value: y, configurable: true })
}

describe('return to the results', () => {
  beforeEach(() => sessionStorage.clear())
  afterEach(() => vi.restoreAllMocks())

  it('back: only a local search path', () => {
    expect(safeBack('/?q=radar&k=100')).toBe('/?q=radar&k=100')
    expect(safeBack('/')).toBeNull()
    expect(safeBack('//evil.example/?q=x')).toBeNull()
    expect(safeBack('https://evil.example/?q=x')).toBeNull()
    expect(safeBack('/page/x/1')).toBeNull()
    expect(safeBack(42)).toBeNull()
    expect(searchPath('?q=a&k=25')).toBe('/?q=a&k=25')
    expect(readPageState({ title: 't', accession: null, back: '/?q=a' })).toEqual({
      title: 't',
      accession: null,
      back: '/?q=a',
    })
    expect(readPageState({ back: 'javascript:alert(1)' }).back).toBeNull()
    expect(readPageState(null)).toEqual({ title: null, accession: null, back: null })
  })

  it('the position for the same search, also when the map moved; a pure read; once', () => {
    at('?q=radar&k=100&mx=0.1&my=0.2&mz=1', 1500)
    rememberReturn(click)
    // the browser's own restore stays on for the other pages of the tab (jsdom has no value;
    // the e2e checks 'auto' in Chromium)
    expect(window.history.scrollRestoration).not.toBe('manual')
    at('?k=100&q=radar&mx=0.5&my=0.5&mz=2', 0)
    expect(pendingReturn()).toBe(1500)
    expect(pendingReturn()).toBe(1500)
    clearReturn()
    expect(pendingReturn()).toBeNull()
    expect(sessionStorage.getItem(KEY)).toBeNull()
  })

  it('no position for another search', () => {
    at('?q=radar&k=100', 1500)
    rememberReturn(click)
    at('?q=radar&k=25', 0)
    expect(pendingReturn()).toBeNull()
    at('?q=radar&k=100&mode=text_only', 0)
    expect(pendingReturn()).toBeNull()
  })

  it('a click to a new tab keeps nothing', () => {
    at('?q=radar', 900)
    rememberReturn({ ...click, metaKey: true })
    rememberReturn({ ...click, button: 1 })
    expect(sessionStorage.getItem(KEY)).toBeNull()
  })

  it('no storage: no restore and no error', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('quota', 'QuotaExceededError')
    })
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError')
    })
    at('?q=radar', 900)
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError')
    })
    expect(() => rememberReturn(click)).not.toThrow()
    expect(pendingReturn()).toBeNull()
    expect(() => clearReturn()).not.toThrow()
  })

  it('a bad slot value is ignored', () => {
    at('?q=radar', 0)
    sessionStorage.setItem(KEY, '{not json')
    expect(pendingReturn()).toBeNull()
    sessionStorage.setItem(KEY, 'null')
    expect(pendingReturn()).toBeNull()
    sessionStorage.setItem(KEY, JSON.stringify({ s: 'q=radar', y: 'x' }))
    expect(pendingReturn()).toBeNull()
  })
})
