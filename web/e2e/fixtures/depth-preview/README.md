# Depth preview fixtures (NOT valid v1 contract bodies)

`search-100.json` has 100 hits. `openapi/search-v1.yaml` caps a search at 10 hits (`hits`
`maxItems` 10, `rank` ≤ 10, `top_k` ≤ 10); the depth 5–100 comes with the v2 contract
(public-search-v2, P5 UI update). Until then:

- `e2e/fixtures.test.ts` checks this file against the v1 `SearchResponse` with ONLY those
  depth limits lifted; every other rule of v1 applies.
- When v2 lands, check it against the v2 schema and move it next to the other fixtures.

It exists to test the virtualized list and grid at depth 100 (coordinator decision (b),
2026-12-16).
