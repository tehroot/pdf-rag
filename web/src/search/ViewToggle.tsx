import type { ResultView } from './useSearchUrl'
import styles from './Results.module.css'

/** List / Grid: native radio inputs (Tab into the group, arrow keys switch), shown as one control. */
export function ViewToggle({ view, onChange }: { view: ResultView; onChange: (v: ResultView) => void }) {
  return (
    <fieldset className={styles.toggle}>
      <legend className={styles.hidden}>View</legend>
      {(['list', 'grid'] as const).map((v) => (
        <label key={v} className={v === view ? `${styles.option} ${styles.selected}` : styles.option}>
          <input
            type="radio"
            name="result-view"
            value={v}
            checked={v === view}
            onChange={() => onChange(v)}
            className={styles.radio}
          />
          {v === 'list' ? 'List' : 'Grid'}
        </label>
      ))}
    </fieldset>
  )
}
