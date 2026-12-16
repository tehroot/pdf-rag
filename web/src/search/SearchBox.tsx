import { useState, type FormEvent } from 'react'
import type { SearchMode } from '../api/types'
import { depthChoices } from './depth'
import styles from './SearchPage.module.css'

/** Matches the server limit (public-search §3.3); the server counts after normalization. */
const MAX_CHARS = 300

export function SearchBox(props: {
  query: string
  mode: SearchMode
  depth: number
  onSubmit: (q: string, m: SearchMode, k: number) => void
}) {
  const [text, setText] = useState(props.query)
  const [textOnly, setTextOnly] = useState(props.mode === 'text_only')
  const [depth, setDepth] = useState(props.depth)

  function submit(e: FormEvent) {
    e.preventDefault()
    props.onSubmit(text, textOnly ? 'text_only' : 'auto', depth)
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
      <label className={styles.option}>
        Results
        <select value={depth} onChange={(e) => setDepth(Number(e.target.value))}>
          {depthChoices().map((d) => (
            <option key={d} value={d}>
              {d}
            </option>
          ))}
        </select>
      </label>
    </form>
  )
}
