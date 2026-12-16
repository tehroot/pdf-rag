import { MAX_LINES, type RelFilter, type RelKind, type Scope } from './relFilter'
import styles from './MapView.module.css'

const LABELS: Record<RelKind, string> = {
  sim: 'Similar pages',
  doc: 'Same document',
  reldoc: 'Related documents',
  topic: 'Topic links',
}

/**
 * The Relations panel (M7 step 3), over the map. Only the kinds whose files the generation has
 * (relations.json) are offered. Lines appear only for the selection, among the search hits, or
 * (topic links) between topic centers at low zoom.
 */
export function RelationsPanel(props: {
  available: RelKind[]
  filter: RelFilter
  focusName: string | null
  capped: boolean
  onChange: (f: RelFilter) => void
  onClose: () => void
}) {
  const { filter, available } = props
  const set = (patch: Partial<RelFilter>) => props.onChange({ ...filter, ...patch })
  const toggle = (k: RelKind) =>
    set({ kinds: filter.kinds.includes(k) ? filter.kinds.filter((x) => x !== k) : [...filter.kinds, k] })

  return (
    <section className={styles.panel} aria-label="Relations" data-testid="relations-panel">
      <div className={styles.panelHead}>
        <strong>Relations</strong>
        <button type="button" className={styles.secondary} onClick={props.onClose}>
          Close
        </button>
      </div>
      {available.length === 0 ? (
        <p className={styles.cardLine}>This map has no relations yet.</p>
      ) : (
        <>
          <fieldset className={styles.group}>
            <legend>Show</legend>
            {available.map((k) => (
              <label key={k} className={styles.inline}>
                <input type="checkbox" checked={filter.kinds.includes(k)} onChange={() => toggle(k)} />
                {LABELS[k]}
              </label>
            ))}
          </fieldset>
          <label className={styles.field}>
            Minimum strength: {filter.rmin.toFixed(2)}
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={filter.rmin}
              onChange={(e) => set({ rmin: Number(e.target.value) })}
            />
          </label>
          {available.includes('sim') && (
            <fieldset className={styles.group}>
              <legend>Similar pages: hops</legend>
              {([1, 2] as const).map((h) => (
                <label key={h} className={styles.inline}>
                  <input
                    type="radio"
                    name="hops"
                    checked={filter.hops === h}
                    onChange={() => set({ hops: h })}
                  />
                  {h === 1 ? '1 (the 10 nearest)' : `2 (their neighbors too, at most ${MAX_LINES} lines)`}
                </label>
              ))}
            </fieldset>
          )}
          <label className={styles.field}>
            Scope
            <select value={filter.scope} onChange={(e) => set({ scope: e.target.value as Scope })}>
              <option value="all">All</option>
              <option value="topic">The selected topic</option>
              <option value="region">The selected region</option>
              <option value="hits">The search hits</option>
            </select>
          </label>
          {props.capped && <p className={styles.cardLine}>Showing the first {MAX_LINES} lines.</p>}
          {filter.focusDoc && (
            <div className={styles.panelHead}>
              <span className={styles.cardLine}>Document focus: {props.focusName ?? 'a document'}</span>
              <button type="button" className={styles.secondary} onClick={() => set({ focusDoc: null })}>
                Clear focus
              </button>
            </div>
          )}
          <p className={styles.cardLine}>
            Lines show for the selected page or result, among the search hits (scope), and between topics when
            the map is zoomed out.
          </p>
        </>
      )}
    </section>
  )
}
