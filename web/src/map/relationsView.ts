/**
 * The lines and highlights of the Relations layers for one selection, search and filter (M7
 * step 3). Display rule (plan §4.5): never all edges; lines only for the selection, among the
 * search hits (scope = hits), or between topic centers (kind 3, the map shows them at low zoom).
 */
import type { MapMeta } from './data'
import {
  docPages,
  edgesOf,
  loadDocGraph,
  loadDocTable,
  loadDupGroups,
  loadTopicGraph,
  positionOf,
} from './m7data'
import { MAX_LINES, type RelFilter } from './relFilter'

export type XY = [number, number]

export interface Line {
  from: XY
  to: XY
  /** similarity (kind 1) or strength (D, 3) */
  w: number
}

export interface RelatedDoc {
  docId: string
  accession: string | null
  strength: number
  dup: number
  center: XY
  pages: XY[]
}

export interface RelationView {
  pageEdges: Line[]
  dupLinks: Line[]
  /** other pages with the same content as the selected page; null = unknown */
  dupCount: number | null
  related: RelatedDoc[]
  relatedLinks: Line[]
  /** page indices that keep their color (document focus); null = no focus */
  focusPages: number[] | null
  topicLinks: Line[]
  /** kind 1 hit MAX_LINES */
  capped: boolean
}

export interface RelationContext {
  gen: string
  perShard: number
  meta: MapMeta
  available: {
    edges: boolean
    dups: boolean
    docGraph: boolean
    topicGraph: boolean
    docpaths: boolean
    positions: boolean
  }
  /** the selected page (page selection, or the page of a selected hit) */
  sel: {
    pageIndex: number | null
    docId: string | null
    page: number | null
    topic: number
    x: number
    y: number
  } | null
  /** the search hits on the map */
  hits: { docId: string; page: number; x: number; y: number }[]
  filter: RelFilter
}

const EMPTY: RelationView = {
  pageEdges: [],
  dupLinks: [],
  dupCount: null,
  related: [],
  relatedLinks: [],
  focusPages: null,
  topicLinks: [],
  capped: false,
}

function center(pages: XY[]): XY {
  const n = pages.length || 1
  return [pages.reduce((a, p) => a + p[0], 0) / n, pages.reduce((a, p) => a + p[1], 0) / n]
}

/** The page index of page n of a document (from its docpaths shard). */
export async function pageIndexOf(gen: string, docId: string, page: number): Promise<number | null> {
  const pages = await docPages(gen, docId)
  return pages?.find((p) => p.page === page)?.pageIndex ?? null
}

export async function computeRelations(c: RelationContext): Promise<RelationView> {
  if (c.sel && c.sel.pageIndex == null && c.sel.docId && c.sel.page != null && c.available.docpaths) {
    c = { ...c, sel: { ...c.sel, pageIndex: await pageIndexOf(c.gen, c.sel.docId, c.sel.page) } }
  }
  const out: RelationView = {
    ...EMPTY,
    pageEdges: [],
    dupLinks: [],
    related: [],
    relatedLinks: [],
    topicLinks: [],
  }
  const { gen, perShard, meta, filter, available } = c
  const on = (k: string) => filter.kinds.includes(k as never)
  const regionOf = (topic: number) => meta.topics.find((t) => t.id === topic)?.region ?? -1
  const pos = (i: number) => positionOf(gen, i, perShard, available.positions)
  const keep = (topic: number) =>
    !c.sel ||
    filter.scope === 'all' ||
    filter.scope === 'hits' ||
    (filter.scope === 'topic' && topic === c.sel.topic) ||
    (filter.scope === 'region' && regionOf(topic) === regionOf(c.sel.topic))

  // ---- kind 1: page edges ------------------------------------------------------------------
  const pageEdges = async () => {
    if (on('sim') && available.edges) {
      if (filter.scope === 'hits' && available.docpaths) {
        const idx = await Promise.all(c.hits.map((h) => pageIndexOf(gen, h.docId, h.page)))
        const at = new Map<number, XY>()
        idx.forEach((i, k) => i != null && at.set(i, [c.hits[k]?.x ?? 0, c.hits[k]?.y ?? 0]))
        const seen = new Set<string>()
        for (const i of at.keys()) {
          for (const e of (await edgesOf(gen, i, perShard)).edges) {
            const to = at.get(e.page)
            const key = i < e.page ? `${i}-${e.page}` : `${e.page}-${i}`
            if (!to || e.similarity < filter.rmin || seen.has(key)) continue
            seen.add(key)
            out.pageEdges.push({ from: at.get(i) as XY, to, w: e.similarity })
          }
        }
      } else if (c.sel?.pageIndex != null) {
        const from: XY = [c.sel.x, c.sel.y]
        const first = (await edgesOf(gen, c.sel.pageIndex, perShard)).edges.filter(
          (e) => e.similarity >= filter.rmin,
        )
        const firstPos = await Promise.all(first.map((e) => pos(e.page)))
        const hop1: { page: number; at: XY }[] = []
        first.forEach((e, k) => {
          const p = firstPos[k]
          if (!p || !keep(p.topic)) return
          out.pageEdges.push({ from, to: [p.x, p.y], w: e.similarity })
          hop1.push({ page: e.page, at: [p.x, p.y] })
        })
        if (filter.hops === 2) {
          const seen = new Set([c.sel.pageIndex, ...hop1.map((h) => h.page)])
          for (const h of hop1) {
            const next = (await edgesOf(gen, h.page, perShard)).edges.filter(
              (e) => e.similarity >= filter.rmin && !seen.has(e.page),
            )
            const nextPos = await Promise.all(next.map((e) => pos(e.page)))
            for (let k = 0; k < next.length; k++) {
              const p = nextPos[k]
              const e = next[k]
              if (!p || !e || !keep(p.topic)) continue
              if (out.pageEdges.length >= MAX_LINES) {
                out.capped = true
                break
              }
              seen.add(e.page)
              out.pageEdges.push({ from: h.at, to: [p.x, p.y], w: e.similarity })
            }
            if (out.capped) break
          }
        }
      }
    }
  }

  // ---- identical pages of the selected page (CMDU) --------------------------------------------
  const identical = async () => {
    if (c.sel?.pageIndex != null && available.edges && available.dups) {
      const { dupGroup } = await edgesOf(gen, c.sel.pageIndex, perShard)
      if (dupGroup == null) out.dupCount = 0
      else {
        const members = ((await loadDupGroups(gen))?.membersOf(dupGroup) ?? []).filter(
          (m) => m !== c.sel?.pageIndex,
        )
        out.dupCount = members.length
        if (filter.dups) {
          const ps = await Promise.all(members.slice(0, MAX_LINES).map(pos))
          for (const p of ps) if (p) out.dupLinks.push({ from: [c.sel.x, c.sel.y], to: [p.x, p.y], w: 1 })
        }
      }
    }
  }

  // ---- kind D: related documents, and the document focus ----------------------------------------
  const relatedDocs = async () => {
    const doc = filter.focusDoc ?? c.sel?.docId ?? null
    if (doc && available.docpaths) {
      const own = await docPages(gen, doc)
      const ownPages: XY[] = (own ?? []).map((p) => [p.x, p.y])
      const focus = filter.focusDoc ? new Set((own ?? []).map((p) => p.pageIndex)) : null
      if (on('reldoc') && available.docGraph) {
        const [graph, docs] = await Promise.all([loadDocGraph(gen), loadDocTable(gen)])
        const index = docs?.indexOf(doc) ?? -1
        const rels = (graph?.relatedOf(index) ?? []).filter((r) => r.strength >= filter.rmin).slice(0, 10)
        const from = center(ownPages)
        // the related documents' pages: all shards at once, not one after the other
        const ids = rels.map((r) => docs?.docIdAt(r.doc) ?? null)
        const pagesOf = await Promise.all(ids.map((id) => (id ? docPages(gen, id) : Promise.resolve(null))))
        rels.forEach((r, k) => {
          const id = ids[k]
          const pages = pagesOf[k]
          if (!id || !pages?.length) return
          const xy: XY[] = pages.map((p) => [p.x, p.y])
          const at = center(xy)
          out.related.push({
            docId: id,
            accession: docs?.accession(id) ?? null,
            strength: r.strength,
            dup: r.dup,
            center: at,
            pages: xy,
          })
          if (ownPages.length) out.relatedLinks.push({ from, to: at, w: r.strength })
          if (focus) for (const p of pages) focus.add(p.pageIndex)
        })
      }
      out.focusPages = focus ? [...focus] : null
    }
  }

  // ---- kind 3: topic graph -------------------------------------------------------------------
  const topicLinks = async () => {
    if (on('topic') && available.topicGraph) {
      const g = await loadTopicGraph(gen)
      const at = new Map((g?.nodes ?? []).map((n) => [n.id, n.center]))
      for (const l of g?.links ?? []) {
        if (l.w < filter.rmin) continue
        if (c.sel && filter.scope === 'topic' && l.a !== c.sel.topic && l.b !== c.sel.topic) continue
        if (c.sel && filter.scope === 'region') {
          const r = regionOf(c.sel.topic)
          if (regionOf(l.a) !== r || regionOf(l.b) !== r) continue
        }
        const a = at.get(l.a)
        const b = at.get(l.b)
        if (a && b) out.topicLinks.push({ from: a, to: b, w: l.w })
      }
    }
  }

  // the four blocks are independent: run them at once, so the slowest decides, not the sum
  await Promise.all([pageEdges(), identical(), relatedDocs(), topicLinks()])
  return out
}
