import { describe, expect, it } from 'vitest'
import type { TopicInfo } from '../src/map/data'
import {
  candidateTopics,
  interestWords,
  matchTopics,
  parseTopicFilter,
  withTopicFilter,
  type RegionInfo,
} from '../src/map/topicFilter'

const t = (id: number, terms: string[]): TopicInfo => ({
  id,
  region: id % 2,
  size: 10 + id,
  terms,
  center: null,
})
const TOPICS = [
  t(0, ['kalman', 'filter', 'inertial navigation']),
  t(1, ['radar', 'synthetic-aperture', 'signal']),
  t(2, ['infrared', 'imagery', 'Focal plane']),
  t(3, []), // no text (like topic 207 of g1)
  t(4, ['Navigation', 'GPS']),
]
const REGIONS: RegionInfo[] = [
  { id: 0, size: 1, terms: ['nav'], topics: [0, 4] },
  { id: 1, size: 1, terms: ['sensors'], topics: [1, 3] },
]

describe('topic interest matching (M7 step 1b)', () => {
  it('normalizes the box: case, NFKC, punctuation, duplicates', () => {
    expect(interestWords('  Ｒａｄａｒ, radar;Infra-red ')).toEqual(['radar', 'infra', 'red'])
    expect(interestWords('   ')).toEqual([])
  })

  it('a word matches a term token by prefix, case-insensitive; multi-word terms are tokenized', () => {
    expect(matchTopics(TOPICS, ['nav'], false)).toEqual([0, 4])
    expect(matchTopics(TOPICS, ['aperture'], false)).toEqual([1])
    expect(matchTopics(TOPICS, ['focal'], false)).toEqual([2])
    expect(matchTopics(TOPICS, ['avigation'], false)).toEqual([]) // prefix, not substring
  })

  it('several words: any word (OR) by default, all words (AND) with the switch', () => {
    expect(matchTopics(TOPICS, ['radar', 'kalman'], false)).toEqual([0, 1])
    expect(matchTopics(TOPICS, ['kalman', 'nav'], true)).toEqual([0])
    expect(matchTopics(TOPICS, ['radar', 'kalman'], true)).toEqual([])
  })

  it('a topic without terms never matches a word, but its region can choose it', () => {
    expect(matchTopics(TOPICS, ['a', 'n', 'r', 's'], false)).not.toContain(3)
    expect(candidateTopics(TOPICS, REGIONS, [], false, 1)).toEqual([1, 3])
    expect(candidateTopics(TOPICS, REGIONS, ['kalman'], false, 1)).toEqual([0, 1, 3])
  })
})

describe('topic filter in the URL', () => {
  it('round-trips; other params stay; bad ids are dropped', () => {
    const base = new URLSearchParams('q=radar&sel=1_0.5_0.5_2')
    const next = withTopicFilter(base, { text: 'radar nav', all: true, region: 1, chosen: [4, 1, 1] })
    expect(next.get('q')).toBe('radar')
    expect(next.get('sel')).toBe('1_0.5_0.5_2')
    expect(parseTopicFilter(next)).toEqual({ text: 'radar nav', all: true, region: 1, chosen: [1, 4] })
    expect(parseTopicFilter(new URLSearchParams('topics=3,x,-1,2'))).toMatchObject({ chosen: [2, 3] })
    // nothing chosen is an empty list, never topic 0
    expect(parseTopicFilter(new URLSearchParams('topics='))).toMatchObject({ chosen: [] })
    expect(parseTopicFilter(new URLSearchParams('topics=,,'))).toMatchObject({ chosen: [] })
    expect(parseTopicFilter(new URLSearchParams(''))).toEqual({
      text: '',
      all: false,
      region: null,
      chosen: null,
    })
    expect(withTopicFilter(next, { text: '', all: false, region: null, chosen: null }).toString()).toBe(
      'q=radar&sel=1_0.5_0.5_2',
    )
  })
})
