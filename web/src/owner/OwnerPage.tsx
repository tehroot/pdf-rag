import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router'
import { topicLabel, useGeneration } from '../map/data'
import type { Mark } from '../map/view'
import { isHot, LIFT_BANDS, RAMP, topicPalette, type HeatMode } from './heat'
import { OwnerMap, type Focus } from './OwnerMap'
import {
  useFootprint,
  useOwnerIndex,
  useOwnerWindow,
  WINDOWS,
  type OwnerQuery,
  type OwnerTopic,
  type Window,
} from './ownerData'
import styles from './OwnerPage.module.css'

const MIN_SESSIONS = [1, 2, 3, 5] as const
const ROWS = 100

const utc = (ts: number) => new Date(ts * 1000).toISOString().slice(0, 16).replace('T', ' ')
const pct = (v: number) => `${(100 * v).toFixed(1)} %`

/**
 * The owner view (plan owner-query-log-v1 V1): demand heat on the map, the query list and the
 * footprint of one query. Dev builds only (App.tsx); data from `ownerlog serve` via /owner-data.
 * URL state (U1): ?w= window, ?mode= lift|absolute, ?min= minimum sessions per topic.
 */
export default function OwnerPage() {
  const [params, setParams] = useSearchParams()
  const win = (WINDOWS as readonly string[]).includes(params.get('w') ?? '')
    ? (params.get('w') as Window)
    : '7d'
  const mode: HeatMode = params.get('mode') === 'absolute' ? 'absolute' : 'lift'
  const minSessions = Number(params.get('min')) || 1
  const set = (k: string, v: string) =>
    setParams(
      (p) => {
        const n = new URLSearchParams(p)
        n.set(k, v)
        return n
      },
      { replace: true },
    )

  const index = useOwnerIndex()
  const generation = index.data?.generations[0]?.generation ?? null
  const gen = useGeneration(generation)
  const data = useOwnerWindow(generation, win)
  const [tab, setTab] = useState<'queries' | 'topics' | 'regions'>('queries')
  const [picked, setPicked] = useState<OwnerQuery | null>(null)
  const [focus, setFocus] = useState<Focus>(null)
  const requestId = picked?.request_ids[picked.request_ids.length - 1] ?? null
  const footprint = useFootprint(generation, requestId)

  const topics = data.data?.topics
  const palette = useMemo(() => topicPalette(topics ?? [], mode, minSessions), [topics, mode, minSessions])
  const paletteKey = `${generation}|${win}|${mode}|${minSessions}|${data.dataUpdatedAt}`
  const marks: Mark[] = useMemo(
    () =>
      (footprint.data?.hits ?? []).flatMap((h) =>
        h.x != null && h.y != null && h.topic != null
          ? [{ rank: h.rank, x: h.x, y: h.y, topic: h.topic }]
          : [],
      ),
    [footprint.data],
  )
  const byId = useMemo(() => new Map((topics ?? []).map((t) => [t.id, t])), [topics])
  const labelOf = (topic: number) => {
    const t = byId.get(topic)
    const base = topicLabel(gen.data?.meta, topic)
    return t && t.heat > 0
      ? `${base} · heat ${t.heat.toFixed(2)}, lift ${t.lift.toFixed(2)}, ${t.sessions} sessions`
      : base
  }

  function pickQuery(q: OwnerQuery) {
    setPicked(q)
    setFocus(null)
  }
  // fit the view when the footprint of the picked query arrives
  const footKey = footprint.data?.request_id ?? ''
  if (footKey && marks.length && focus?.key !== `q:${footKey}`) setFocus({ key: `q:${footKey}`, marks })

  if (index.isError)
    return (
      <p className={styles.note}>
        No owner data. Run <code>ownerlog run</code>, then <code>ownerlog serve</code>.
      </p>
    )
  if (index.isSuccess && !generation) return <p className={styles.note}>The owner exports are empty.</p>

  const s = data.data?.summary
  const notOnMap = footprint.data ? footprint.data.hits.length - marks.length : 0

  return (
    <div className={styles.page} data-testid="owner-page">
      <section className={styles.side}>
        <h1 className={styles.title}>Query log</h1>
        <div className={styles.controls}>
          <Choice label="Window" value={win} options={WINDOWS} onChange={(v) => set('w', v)} />
          <Choice
            label="Color"
            value={mode}
            options={['lift', 'absolute'] as const}
            onChange={(v) => set('mode', v)}
          />
          <label className={styles.min}>
            Min. sessions
            <select value={minSessions} onChange={(e) => set('min', e.target.value)}>
              {MIN_SESSIONS.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
        </div>
        {s && (
          <p className={styles.note}>
            {s.records} searches, {s.counted} counted, {s.distinct_queries} distinct, {s.sessions} sessions
            {s.owner_left_out ? `; ${s.owner_left_out} own searches left out` : ''}. As of {utc(s.asof)} UTC.
            Off the map: {pct(s.not_on_map_share)}. Latency p50 {s.total_ms_p50 ?? '–'} ms, p95{' '}
            {s.total_ms_p95 ?? '–'} ms.
          </p>
        )}
        <Legend mode={mode} />
        <div className={styles.tabs} role="tablist">
          {(['queries', 'topics', 'regions'] as const).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>
              {t[0]!.toUpperCase() + t.slice(1)}
            </button>
          ))}
        </div>
        <div className={styles.list}>
          {tab === 'queries' && data.data && (
            <QueryTable queries={data.data.queries} picked={picked} onPick={pickQuery} labelOf={labelOf} />
          )}
          {tab === 'topics' && data.data && (
            <TopicTable
              topics={data.data.topics}
              minSessions={minSessions}
              labelOf={(id) => topicLabel(gen.data?.meta, id)}
              onPick={(t) => {
                setPicked(null)
                if (t.center) setFocus({ key: `t:${t.id}:${Date.now()}`, point: t.center })
              }}
            />
          )}
          {tab === 'regions' && data.data && (
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>Region</th>
                  <th>Terms</th>
                  <th className={styles.n}>Share</th>
                  <th className={styles.n}>Lift</th>
                  <th className={styles.n}>Sessions</th>
                </tr>
              </thead>
              <tbody>
                {[...data.data.regions]
                  .filter((r) => r.heat > 0)
                  .sort((a, b) => b.heat - a.heat)
                  .map((r) => (
                    <tr key={r.id}>
                      <td>{r.id}</td>
                      <td>{r.terms.slice(0, 4).join(', ')}</td>
                      <td className={styles.n}>{pct(r.share)}</td>
                      <td className={styles.n}>{r.lift.toFixed(2)}</td>
                      <td className={styles.n}>{r.sessions}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
      <section className={styles.mapBox}>
        {picked && (
          <p className={styles.note} data-testid="owner-footprint">
            Footprint of “{picked.text}” ({utc(footprint.data?.ts ?? picked.last)} UTC): {marks.length} hits
            on the map
            {notOnMap ? `, ${notOnMap} not on the map` : ''}.{' '}
            <button className={styles.link} onClick={() => setPicked(null)}>
              Clear
            </button>
          </p>
        )}
        {gen.data && generation ? (
          <OwnerMap
            generation={generation}
            zmax={gen.data.meta.tiles.zmax}
            present={gen.data.present}
            palette={palette}
            paletteKey={paletteKey}
            marks={picked ? marks : []}
            focus={focus}
            labelOf={labelOf}
          />
        ) : (
          <p className={styles.note}>{gen.isError ? 'The map files did not load.' : 'Loading the map.'}</p>
        )}
      </section>
    </div>
  )
}

function Choice<T extends string>(p: {
  label: string
  value: T
  options: readonly T[]
  onChange: (v: T) => void
}) {
  return (
    <div className={styles.choice} role="group" aria-label={p.label}>
      <span>{p.label}</span>
      {p.options.map((o) => (
        <button key={o} aria-pressed={p.value === o} onClick={() => p.onChange(o)}>
          {o}
        </button>
      ))}
    </div>
  )
}

function Legend({ mode }: { mode: HeatMode }) {
  if (mode === 'lift')
    return (
      <p className={styles.legend}>
        Lift = share of the searches / share of the pages.
        {LIFT_BANDS.map((b) => (
          <span key={b.label}>
            <i style={{ background: `rgb(${b.rgb.join(',')})` }} />
            {b.label}
          </span>
        ))}
      </p>
    )
  return (
    <p className={styles.legend}>
      Share of the searches, least to most.
      <span>
        {RAMP.map((c) => (
          <i key={c.join(',')} style={{ background: `rgb(${c.join(',')})` }} />
        ))}
      </span>
    </p>
  )
}

function QueryTable(p: {
  queries: OwnerQuery[]
  picked: OwnerQuery | null
  onPick: (q: OwnerQuery) => void
  labelOf: (topic: number) => string
}) {
  return (
    <table className={styles.table}>
      <thead>
        <tr>
          <th>Query</th>
          <th className={styles.n}>Count</th>
          <th className={styles.n}>Sessions</th>
          <th>Last (UTC)</th>
        </tr>
      </thead>
      <tbody>
        {p.queries.slice(0, ROWS).map((q) => (
          <tr
            key={q.norm}
            className={p.picked?.norm === q.norm ? styles.picked : undefined}
            title={q.topics.map(([t]) => p.labelOf(t).split(' · ')[0]).join('; ')}
          >
            <td>
              <button className={styles.link} onClick={() => p.onPick(q)}>
                {q.text}
              </button>
            </td>
            <td className={styles.n}>{q.count}</td>
            <td className={styles.n}>{q.sessions}</td>
            <td>{utc(q.last)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function TopicTable(p: {
  topics: OwnerTopic[]
  minSessions: number
  labelOf: (id: number) => string
  onPick: (t: OwnerTopic) => void
}) {
  const rows = p.topics
    .filter((t) => isHot(t, p.minSessions))
    .sort((a, b) => b.heat - a.heat)
    .slice(0, ROWS)
  return (
    <table className={styles.table}>
      <thead>
        <tr>
          <th>Topic</th>
          <th className={styles.n}>Pages</th>
          <th className={styles.n}>Share</th>
          <th className={styles.n}>Lift</th>
          <th className={styles.n}>Sessions</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((t) => (
          <tr key={t.id}>
            <td>
              <button className={styles.link} onClick={() => p.onPick(t)}>
                {t.id}: {p.labelOf(t.id)}
              </button>
            </td>
            <td className={styles.n}>{t.size.toLocaleString('en-US')}</td>
            <td className={styles.n}>{pct(t.share)}</td>
            <td className={styles.n}>{t.lift.toFixed(2)}</td>
            <td className={styles.n}>{t.sessions}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
