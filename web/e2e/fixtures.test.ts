import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { Ajv2020 } from 'ajv/dist/2020.js'
import { parse } from 'yaml'

/**
 * The mocked API of the CI e2e serves these fixtures, so they must be valid contract bodies (C1).
 * A contract change that breaks a fixture breaks this test.
 */
const contract = parse(readFileSync(new URL('../../openapi/search-v1.yaml', import.meta.url), 'utf8'))
const ID = 'https://contract.local/search-v1'
const ajv = new Ajv2020({ strict: false, validateFormats: false, allErrors: true })
ajv.addSchema({ $id: ID, components: contract.components })

function check(schema: string, body: unknown) {
  const validate = ajv.getSchema(`${ID}#/components/schemas/${schema}`)
  if (!validate) throw new Error(`no schema ${schema}`)
  const ok = validate(body)
  return { ok, errors: JSON.stringify(validate.errors) }
}

const fixture = (name: string): unknown =>
  JSON.parse(readFileSync(new URL(`./fixtures/${name}`, import.meta.url), 'utf8'))

describe('e2e fixtures match openapi/search-v1.yaml', () => {
  it.each([
    ['search.json', 'SearchResponse'],
    ['search-empty.json', 'SearchResponse'],
    ['overlay.json', 'Overlay'],
    ['error-busy.json', 'Error'],
    ['error-query-expired.json', 'Error'],
    // broker-only bodies (draft 5): the pdf-rag-api Lambda sends them, server-search never
    ['error-quota.json', 'Error'],
    ['error-home-offline.json', 'Error'],
    ['error-unauthorized.json', 'Error'],
    ['job-accepted.json', 'JobAccepted'],
    ['job-queued.json', 'JobView'],
    ['job-running.json', 'JobView'],
    ['job-search-done.json', 'JobView'],
    ['job-overlay-done.json', 'JobView'],
    ['job-error.json', 'JobView'],
    ['health-online.json', 'BrokerHealth'],
    ['health-member.json', 'BrokerHealth'],
    ['health-offline.json', 'BrokerHealth'],
  ])('%s is a valid %s', (file, schema) => {
    const r = check(schema, fixture(file))
    expect(r.ok, r.errors).toBe(true)
  })

  it('the public search response refuses `internal` (the broker strips it)', () => {
    const body = {
      ...(fixture('search.json') as object),
      internal: { embedding: { visual: null, text: null } },
    }
    expect(check('SearchResponse', body).ok).toBe(false)
  })

  it('the browser request body is a PublicSearchRequest, never a SearchRequest', () => {
    expect(check('PublicSearchRequest', { query: 'infrared', mode: 'auto' }).ok).toBe(true)
    expect(check('PublicSearchRequest', { query: 'infrared', mode: 'auto', top_k: 10 }).ok).toBe(true)
    expect(
      check('PublicSearchRequest', { query: 'q', request_id: '0193f6a2-7b5c-7d3e-9f10-123456789abc' }).ok,
    ).toBe(false)
  })

  it('depth-preview/search-100.json is a valid SearchResponse once the v1 depth limits are lifted', () => {
    // NOT a v1 body (v1: hits ≤ 10, rank ≤ 10); see depth-preview/README.md. Switch to v2 when it lands.
    const lifted = JSON.parse(JSON.stringify(contract.components))
    lifted.schemas.SearchResponse.properties.hits.maxItems = 100
    lifted.schemas.Hit.properties.rank.maximum = 100
    const id = 'https://contract.local/search-v1-depth-preview'
    const a = new Ajv2020({ strict: false, validateFormats: false, allErrors: true })
    a.addSchema({ $id: id, components: lifted })
    const validate = a.getSchema(`${id}#/components/schemas/SearchResponse`)!
    const body = fixture('depth-preview/search-100.json')
    expect(validate(body), JSON.stringify(validate.errors)).toBe(true)
    // and it really breaks v1, so it cannot pass as a v1 fixture by mistake
    expect(check('SearchResponse', body).ok).toBe(false)
  })
})
