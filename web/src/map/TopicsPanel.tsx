import type { MapMeta, PageTypeNames } from './data'
import { FLAG_CHIPS, toggle, type PageTypeFilter } from './pageTypeFilter'
import { candidateTopics, interestWords, type TopicFilter } from './topicFilter'
import styles from './MapView.module.css'

/** Rows shown at most; more candidates ask for more words. */
const SHOW = 200

function terms(t: { terms: string[] }): string {
  const w = t.terms.filter((x) => x.trim() !== '').slice(0, 6)
  return w.length ? w.join(', ') : 'no text'
}

/**
 * The topic interest filter (M7 step 1b), over the map: words and a region give the candidate
 * topics; a checkbox each drops a wrong match. The chosen topics keep their color, the rest fade.
 */
export function TopicsPanel(props: {
  meta: MapMeta
  filter: TopicFilter
  /** the page-type section (page-type v1 §6.3), or null when the generation has no page types */
  pageTypes: PageTypesSection | null
  onChange: (f: TopicFilter) => void
  onClose: () => void
}) {
  const { meta, filter } = props
  const regions = meta.regions ?? []
  // names.json (page-type add-on) when present: the region and topic names of the map, not the
  // generation's c-TF-IDF terms (those list page-type words such as "figure", "fig", "vol")
  const names = props.pageTypes?.names
  const regionName = new Map((names?.regions ?? []).map((r) => [r.id, r.name]))
  const topicName = new Map((names?.topics ?? []).map((t) => [t.id, t.name]))
  const byId = new Map(meta.topics.map((t) => [t.id, t]))
  const candidates = candidateTopics(
    meta.topics,
    regions,
    interestWords(filter.text),
    filter.all,
    filter.region,
  )
  const chosen = new Set(filter.chosen ?? [])

  // a new box, switch or region gives a new candidate list: all of it is chosen
  const update = (text: string, all: boolean, region: number | null) =>
    props.onChange({
      text,
      all,
      region,
      chosen:
        text.trim() || region != null
          ? candidateTopics(meta.topics, regions, interestWords(text), all, region)
          : null,
    })

  const toggle = (id: number) => {
    const next = new Set(chosen)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    props.onChange({ ...filter, chosen: [...next].sort((a, b) => a - b) })
  }

  return (
    <section className={styles.panel} aria-label="Topics" data-testid="topics-panel">
      <div className={styles.panelHead}>
        <strong>Topics</strong>
        <button type="button" className={styles.secondary} onClick={props.onClose}>
          Close
        </button>
      </div>
      {props.pageTypes && <PageTypes {...props.pageTypes} />}
      <label className={styles.field}>
        Words
        <input
          type="search"
          value={filter.text}
          placeholder="for example radar, kalman"
          onChange={(e) => update(e.target.value, filter.all, filter.region)}
        />
      </label>
      <label className={styles.inline}>
        <input
          type="checkbox"
          checked={filter.all}
          onChange={(e) => update(filter.text, e.target.checked, filter.region)}
        />
        All words
      </label>
      <label className={styles.field}>
        Region
        <select
          value={filter.region ?? ''}
          onChange={(e) =>
            update(filter.text, filter.all, e.target.value === '' ? null : Number(e.target.value))
          }
        >
          <option value="">None</option>
          {regions.map((r) => (
            <option key={r.id} value={r.id}>
              {`${r.id}: ${regionName.get(r.id) ?? terms(r)}`}
            </option>
          ))}
        </select>
      </label>

      {candidates.length > 0 && (
        <>
          <div className={styles.panelHead}>
            <span className={styles.cardLine} data-testid="topics-count">
              {chosen.size} of {candidates.length} topics chosen
            </span>
            <span className={styles.cardActions}>
              <button
                type="button"
                className={styles.secondary}
                onClick={() => props.onChange({ ...filter, chosen: candidates })}
              >
                All
              </button>
              <button
                type="button"
                className={styles.secondary}
                onClick={() => props.onChange({ ...filter, chosen: [] })}
              >
                None
              </button>
            </span>
          </div>
          <ul className={styles.topicList}>
            {candidates.slice(0, SHOW).map((id) => {
              const t = byId.get(id)
              return (
                <li key={id}>
                  <label className={styles.inline}>
                    <input type="checkbox" checked={chosen.has(id)} onChange={() => toggle(id)} />
                    <span>
                      {topicName.get(id) ?? (t ? terms(t) : `topic ${id}`)}
                      <span className={styles.cardLine}> · {t?.size ?? 0} pages</span>
                    </span>
                  </label>
                </li>
              )
            })}
          </ul>
          {candidates.length > SHOW && (
            <p className={styles.cardLine}>
              Showing {SHOW} of {candidates.length}. Add words to narrow the list.
            </p>
          )}
        </>
      )}
      {(filter.text.trim() || filter.region != null) && candidates.length === 0 && (
        <p className={styles.cardLine}>No topic matches.</p>
      )}
      {filter.chosen != null && (
        <button
          type="button"
          className={styles.secondary}
          onClick={() => props.onChange({ text: '', all: false, region: null, chosen: null })}
        >
          Clear the topic filter
        </button>
      )}
    </section>
  )
}

export interface PageTypesSection {
  names: PageTypeNames
  filter: PageTypeFilter | null
  open: boolean
  /** pages that pass the filter, once the page types are loaded; else null */
  matching: number | null
  loading: boolean
  onOpen: (open: boolean) => void
  onChange: (f: PageTypeFilter | null) => void
}

/**
 * The page-type filter: one chip per primary type (1-7) and two flag chips. Opening the section
 * loads the page types of all pages; the pages that fail the filter fade on the map.
 */
function PageTypes(p: PageTypesSection) {
  const types = p.names.types.filter((t) => t.code >= 1 && t.code <= 7)
  const flagName = new Map(p.names.field_layout.flags.map((f) => [f.bit, f.name]))
  const flags = FLAG_CHIPS.filter((b) => flagName.has(b))
  const on = (kind: 'type' | 'flag', code: number) =>
    (kind === 'type' ? p.filter?.types : p.filter?.flags)?.includes(code) ?? false
  return (
    <div className={styles.group} role="group" aria-label="Page type" data-testid="page-type-section">
      <button
        type="button"
        className={styles.secondary}
        aria-expanded={p.open}
        onClick={() => p.onOpen(!p.open)}
      >
        {p.filter ? 'Page type (filter on)' : 'Page type'}
      </button>
      {p.open && (
        <>
          <div className={styles.chips}>
            {types.map((t) => (
              <button
                key={t.code}
                type="button"
                className={styles.chip}
                aria-pressed={on('type', t.code)}
                onClick={() => p.onChange(toggle(p.filter, 'type', t.code))}
              >
                <span className={styles.swatch} style={{ background: t.color }} aria-hidden="true" />
                {t.name}
                <span className={styles.cardLine}>{t.pages.toLocaleString('en-US')}</span>
              </button>
            ))}
          </div>
          {flags.length > 0 && (
            <div className={styles.chips}>
              {flags.map((b) => (
                <button
                  key={b}
                  type="button"
                  className={styles.chip}
                  aria-pressed={on('flag', b)}
                  onClick={() => p.onChange(toggle(p.filter, 'flag', b))}
                >
                  {flagName.get(b)}
                </button>
              ))}
            </div>
          )}
          {p.filter && (
            <div className={styles.panelHead}>
              <span className={styles.cardLine} data-testid="page-type-count">
                {p.loading || p.matching == null
                  ? 'Loading page types…'
                  : `${p.matching.toLocaleString('en-US')} pages match`}
              </span>
              <button type="button" className={styles.secondary} onClick={() => p.onChange(null)}>
                Clear
              </button>
            </div>
          )}
        </>
      )}
    </div>
  )
}
