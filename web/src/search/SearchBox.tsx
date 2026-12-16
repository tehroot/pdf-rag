import { useState, type FormEvent } from 'react'
import type { SearchMode } from '../api/types'
import styles from './SearchPage.module.css'

/** Matches the server limit (public-search §3.3); the server counts after normalization. */
const MAX_CHARS = 300

export function SearchBox(props: {
  query: string
  mode: SearchMode
  onSubmit: (q: string, m: SearchMode) => void
}) {
  const [text, setText] = useState(props.query)
  const [textOnly, setTextOnly] = useState(props.mode === 'text_only')

  function submit(e: FormEvent) {
    e.preventDefault()
    props.onSubmit(text, textOnly ? 'text_only' : 'auto')
  }

  return (
    <form role="search" className={styles.form} onSubmit={submit}>
      <input
        className={styles.input}
        type="search"
        name="q"
        aria-label="Search the archive"
        value={text}
        maxLength={MAX_CHARS}
        onChange={(e) => setText(e.target.value)}
        autoFocus
      />
      <button className={styles.button} type="submit">
        Search
      </button>
      <label className={styles.option}>
        <input type="checkbox" checked={textOnly} onChange={(e) => setTextOnly(e.target.checked)} />
        Text only
      </label>
    </form>
  )
}
