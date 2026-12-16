import type { MapMeta } from './data'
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
  onChange: (f: TopicFilter) => void
  onClose: () => void
}) {
  const { meta, filter } = props
  const regions = meta.regions ?? []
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
              {`${r.id}: ${terms(r)}`}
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
                      {t ? terms(t) : `topic ${id}`}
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
