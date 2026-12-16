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
    expect(
      check('PublicSearchRequest', { query: 'q', request_id: '0193f6a2-7b5c-7d3e-9f10-123456789abc' }).ok,
    ).toBe(false)
  })
})
