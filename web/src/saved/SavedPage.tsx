import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { pageUrl } from '../api/client'
import { LazyMount } from '../app/LazyMount'
import { RetryImage } from '../app/RetryImage'
import { useCurrentGeneration, useDocTable } from '../map/data'
import { downloadText } from './download'
import {
  buildExport,
  docName,
  EXPORTS,
  exportFileName,
  groupByDoc,
  toMarkdown,
  type ExportFormat,
} from './format'
import { MAX_FILE_BYTES, parseExport } from './importFile'
import { FULL_TEXT, SaveToggle } from './SaveToggle'
import {
  clearRecent,
  fillAccessions,
  isFull,
  liveItems,
  mergeItems,
  removeAll,
  removePage,
  setNote,
  type MergeResult,
  type SavedItem,
} from './store'
import { useMemoryOnly, useSavedState } from './useSaved'
import styles from './Saved.module.css'

function pageHref(it: { doc_id: string; page: number }): string {
  return `/page/${it.doc_id}/${it.page}`
}

function plural(n: number, one: string, many: string): string {
  return `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`
}

function importText(r: MergeResult, skipped: number): string {
  const parts = [
    r.added ? `${plural(r.added, 'page', 'pages')} added` : null,
    r.updated ? `${r.updated.toLocaleString('en-US')} updated` : null,
    r.removed ? `${r.removed.toLocaleString('en-US')} removed` : null,
    skipped ? `${skipped.toLocaleString('en-US')} skipped (not valid)` : null,
    r.left ? `${r.left.toLocaleString('en-US')} left out (the list is full)` : null,
  ].filter(Boolean)
  return parts.length ? `${parts.join(', ')}.` : 'No new pages in this file.'
}

function NoteEditor(props: { item: SavedItem; onDone: () => void }) {
  const [text, setText] = useState(props.item.note ?? '')
  return (
    <form
      className={styles.noteForm}
      onSubmit={(e) => {
        e.preventDefault()
        setNote(props.item.doc_id, props.item.page, text)
        props.onDone()
      }}
    >
      <input
        className={styles.noteInput}
        aria-label={`Note for page ${props.item.page}`}
        maxLength={500}
        value={text}
        autoFocus
        onChange={(e) => setText(e.target.value)}
      />
      <button type="submit" className={styles.button}>
        Save note
      </button>
      <button type="button" className={styles.button} onClick={props.onDone}>
        Cancel
      </button>
    </form>
  )
}

function SavedRow(props: { item: SavedItem }) {
  const { item } = props
  const [editing, setEditing] = useState(false)
  return (
    <li className={styles.row} data-testid="saved-row">
      <LazyMount className={styles.thumbBox}>
        <RetryImage
          className={styles.thumb}
          src={pageUrl(item.doc_id, item.page, 256)}
          alt=""
          width={72}
          wrap={(img) => (
            <Link to={pageHref(item)} tabIndex={-1} aria-hidden>
              {img}
            </Link>
          )}
        />
      </LazyMount>
      <div className={styles.rowBody}>
        <Link to={pageHref(item)} className={styles.rowName}>
          Page {item.page}
        </Link>
        {item.query && <div className={styles.muted}>Search: {item.query}</div>}
        {editing ? (
          <NoteEditor item={item} onDone={() => setEditing(false)} />
        ) : (
          item.note && <p className={styles.note}>{item.note}</p>
        )}
      </div>
      <div className={styles.rowActions}>
        {!editing && (
          <button type="button" className={styles.button} onClick={() => setEditing(true)}>
            {item.note ? 'Edit note' : 'Add note'}
          </button>
        )}
        <button
          type="button"
          className={styles.button}
          aria-label={`Remove page ${item.page}`}
          onClick={() => removePage(item.doc_id, item.page)}
        >
          Remove
        </button>
      </div>
    </li>
  )
}

export function SavedPage() {
  const state = useSavedState()
  const memoryOnly = useMemoryOnly()
  const [status, setStatus] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const live = liveItems(state)
  const groups = groupByDoc(state.saved)

  // A page saved from the page view or the map has no accession yet: fill it from the map's
  // document table (docs.bin, static and cached), only when one is missing.
  const needDocs = [...live, ...state.recent].some((x) => x.accession == null)
  const current = useCurrentGeneration(needDocs)
  const docs = useDocTable(current.data ?? null, needDocs)
  useEffect(() => {
    if (docs.data) fillAccessions((id) => docs.data.accession(id))
  }, [docs.data])

  function exportAs(format: ExportFormat) {
    const now = new Date()
    const spec = EXPORTS.find((e) => e.format === format)!
    downloadText(
      exportFileName(format, now),
      spec.type,
      buildExport(format, state.saved, window.location.origin, now),
    )
  }

  async function onImport(file: File) {
    if (file.size > MAX_FILE_BYTES) {
      setStatus('This file is too large (more than 2 MB).')
      return
    }
    const parsed = parseExport(await file.text(), Date.now())
    if ('error' in parsed) setStatus(parsed.error)
    else setStatus(importText(mergeItems(parsed.items), parsed.skipped))
  }

  async function copyLinks() {
    try {
      await navigator.clipboard.writeText(toMarkdown(live, window.location.origin))
      setStatus('Links copied.')
    } catch {
      setStatus('The browser did not allow the copy.')
    }
  }

  return (
    <article className={styles.page}>
      <h1 className={styles.title}>Saved pages</h1>

      {memoryOnly && (
        <p className={styles.warning} data-testid="saved-memory-only">
          This list is not kept after you close this page. Export it to keep it.
        </p>
      )}

      <div className={styles.toolbar}>
        {live.length > 0 && (
          <>
            <div role="group" aria-label="Export" className={styles.group}>
              <span className={styles.muted}>Export</span>
              {EXPORTS.map((e) => (
                <button
                  key={e.format}
                  type="button"
                  className={styles.button}
                  onClick={() => exportAs(e.format)}
                >
                  {e.label}
                </button>
              ))}
            </div>
            <button type="button" className={styles.button} onClick={() => void copyLinks()}>
              Copy links
            </button>
          </>
        )}
        <button type="button" className={styles.button} onClick={() => fileInput.current?.click()}>
          Import
        </button>
        <input
          ref={fileInput}
          type="file"
          accept="application/json,.json"
          hidden
          data-testid="saved-import"
          onChange={(e) => {
            const f = e.target.files?.[0]
            e.target.value = ''
            if (f) void onImport(f)
          }}
        />
        {live.length > 0 && (
          <button
            type="button"
            className={styles.button}
            onClick={() => {
              if (window.confirm(`Remove all ${plural(live.length, 'saved page', 'saved pages')}?`))
                removeAll()
            }}
          >
            Remove all
          </button>
        )}
      </div>

      <p role="status" className={styles.status}>
        {status}
      </p>

      {live.length === 0 ? (
        <p className={styles.muted}>No saved pages. Use Save on a result or a page to add it here.</p>
      ) : (
        <>
          <p className={styles.muted}>
            {plural(live.length, 'page', 'pages')} in {plural(groups.length, 'document', 'documents')}
          </p>
          {isFull(state) && <p className={styles.warning}>{FULL_TEXT}</p>}
          {groups.map((g) => (
            <section key={g.doc_id} className={styles.doc} aria-label={docName(g)}>
              <h2 className={styles.docName}>
                {g.title && g.accession ? (
                  <>
                    <span className={styles.accession}>{g.accession}</span> {g.title}
                  </>
                ) : (
                  docName(g)
                )}
              </h2>
              <ul className={styles.rows}>
                {g.pages.map((p) => (
                  <SavedRow key={p.page} item={p} />
                ))}
              </ul>
            </section>
          ))}
        </>
      )}

      {state.recent.length > 0 && (
        <section className={styles.recent} aria-labelledby="recent-title">
          <div className={styles.recentHead}>
            <h2 id="recent-title" className={styles.docName}>
              Recently viewed
            </h2>
            <button type="button" className={styles.button} onClick={clearRecent}>
              Clear
            </button>
          </div>
          <ul className={styles.recentList}>
            {state.recent.map((r) => (
              <li key={`${r.doc_id}#${r.page}`} className={styles.recentRow} data-testid="recent-row">
                <Link to={pageHref(r)}>
                  {docName(r)}, page {r.page}
                </Link>
                <SaveToggle info={r} />
              </li>
            ))}
          </ul>
        </section>
      )}
    </article>
  )
}
