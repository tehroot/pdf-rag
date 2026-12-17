import { findSaved, isFull, MAX_SAVED, removePage, savePage, type PageInfo } from './store'
import { useSavedState } from './useSaved'
import styles from './Saved.module.css'

export const FULL_TEXT = `The list is full (${MAX_SAVED.toLocaleString('en-US')} pages). Remove some or export the list.`

/**
 * The Save toggle of a page (plan §2.4): "Save" adds the page; "Saved" (aria-pressed) shows the
 * state, and a second click removes it. The text names the state, so it never contradicts it.
 */
export function SaveToggle(props: { info: PageInfo; label?: string; small?: boolean }) {
  const state = useSavedState()
  const saved = findSaved(props.info.doc_id, props.info.page, state) != null
  const full = !saved && isFull(state)
  return (
    <button
      type="button"
      className={props.small ? styles.toggleSmall : styles.toggle}
      aria-pressed={saved}
      disabled={full}
      title={full ? FULL_TEXT : undefined}
      onClick={() => (saved ? removePage(props.info.doc_id, props.info.page) : savePage(props.info))}
    >
      {saved ? 'Saved' : (props.label ?? 'Save')}
    </button>
  )
}
