import type { components } from './schema.gen'

type Schemas = components['schemas']

/** Types generated from openapi/search-v1.yaml (C1). A contract change that breaks the app breaks the build. */
export type PublicSearchRequest = Schemas['PublicSearchRequest']
export type SearchResponse = Schemas['SearchResponse']
export type Hit = Schemas['Hit']
export type Overlay = Schemas['Overlay']
export type ErrorBody = Schemas['Error']
export type ErrorCode = ErrorBody['error']['code']
export type SearchMode = NonNullable<PublicSearchRequest['mode']>
