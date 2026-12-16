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
}) {
  return (
    <section className={styles.card} aria-label="Selection" data-testid="selection-card">
      <p className={styles.cardTitle}>{props.title}</p>
      {props.lines.map((l) => (
        <p key={l} className={styles.cardLine}>
          {l}
        </p>
      ))}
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
