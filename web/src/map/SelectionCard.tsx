import type { ReactNode } from 'react'
import type { ScoreRow } from './selection'
import styles from './MapView.module.css'

/** The card of the map selection: what is selected, and Open / Clear. */
export function SelectionCard(props: {
  title: string
  lines: string[]
  openLabel: string
  onOpen: (() => void) | null
  onClear: () => void
  /** more buttons (M7: identical pages, document focus) */
  actions?: { label: string; onClick: () => void; pressed?: boolean }[]
  /** more content under the lines (the page-type scores) */
  extra?: ReactNode
}) {
  return (
    <section className={styles.card} aria-label="Selection" data-testid="selection-card">
      <p className={styles.cardTitle}>{props.title}</p>
      {props.lines.map((l) => (
        <p key={l} className={styles.cardLine}>
          {l}
        </p>
      ))}
      {props.extra}
      <div className={styles.cardActions}>
        <button
          type="button"
          className={styles.primary}
          onClick={props.onOpen ?? undefined}
          disabled={!props.onOpen}
        >
          {props.openLabel}
        </button>
        <button type="button" className={styles.secondary} onClick={props.onClear}>
          Clear
        </button>
      </div>
      {props.actions && props.actions.length > 0 && (
        <div className={styles.cardActions}>
          {props.actions.map((a) => (
            <button
              key={a.label}
              type="button"
              className={styles.secondary}
              aria-pressed={a.pressed}
              onClick={a.onClick}
            >
              {a.label}
            </button>
          ))}
        </div>
      )}
    </section>
  )
}

/** The page-type scores of a page (plan page-type-v1 §6.3a): a bar and the value per score. */
export function ScoreTable(props: { rows: ScoreRow[] }) {
  if (props.rows.length === 0) return null
  return (
    <table className={styles.scores} data-testid="page-type-scores">
      <caption className={styles.cardLine}>Page-type scores</caption>
      <tbody>
        {props.rows.map((r) => (
          <tr key={r.name} className={r.mark === 'primary type' ? styles.scorePrimary : undefined}>
            <th scope="row">{r.name}</th>
            <td className={styles.scoreBar} aria-hidden="true">
              <span
                style={{ width: `${Math.round(r.value * 100)}%`, background: r.color ?? 'var(--text-muted)' }}
              />
            </td>
            <td>{r.value.toFixed(2)}</td>
            <td>{r.mark ?? ''}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
