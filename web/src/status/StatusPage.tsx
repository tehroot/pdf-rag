import { useHealth } from '../api/queries'
import { useAuth } from '../auth/context'
import { asOwnerQueryStats, type ServiceState, useClusterStats } from './statusApi'
import styles from './StatusPage.module.css'

function fmtInt(n: number | null | undefined): string {
  return n == null ? '—' : n.toLocaleString('en-US')
}

function fmtPct(n: number | null | undefined): string {
  return n == null ? '—' : `${n.toFixed(1)}%`
}

function fmtGb(n: number | null | undefined): string {
  return n == null ? '—' : `${n.toFixed(1)} GB`
}

function fmtMs(n: number | null | undefined): string {
  if (n == null) return '—'
  return n >= 1000 ? `${(n / 1000).toFixed(2)} s` : `${Math.round(n)} ms`
}

function fmtUptime(seconds: number | null | undefined): string {
  if (seconds == null || seconds < 0) return '—'
  const d = Math.floor(seconds / 86400)
  const h = Math.floor((seconds % 86400) / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

function stateClass(s: ServiceState): string {
  if (s === 'online') return styles.stateOnline ?? ''
  if (s === 'offline') return styles.stateOffline ?? ''
  return styles.stateDegraded ?? ''
}

function progressClass(pct: number): string {
  const base = styles.progress ?? ''
  if (pct >= 90) return `${base} ${styles.progressHigh ?? ''}`
  if (pct >= 75) return `${base} ${styles.progressWarn ?? ''}`
  return base
}

function ProgressBar({ pct, label }: { pct: number | null | undefined; label: string }) {
  const clamped = pct == null ? 0 : Math.max(0, Math.min(100, pct))
  return <progress className={progressClass(clamped)} value={clamped} max={100} aria-label={label} />
}

export function StatusPage() {
  const auth = useAuth()
  const healthQuery = useHealth(auth.status === 'signedIn')
  const statsQuery = useClusterStats()
  const health = healthQuery.data
  const stats = statsQuery.data

  const overall: ServiceState =
    stats?.overall_status ??
    (health?.status === 'offline' ? 'offline' : health?.status === 'online' ? 'online' : 'degraded')

  const generated = stats?.generated_at ? new Date(stats.generated_at) : null
  const updatedText =
    generated && !Number.isNaN(generated.getTime())
      ? generated.toLocaleString()
      : 'Waiting for telemetry snapshot'

  const ownerQueries = health?.tier === 'owner' ? asOwnerQueryStats(health.query_stats) : null
  const hourly = ownerQueries?.hourly_24h ?? []
  const maxHourly = Math.max(1, ...hourly.map((h) => h.count))

  return (
    <div className={styles.page} data-testid="status-page">
      <div className={styles.topRow}>
        <div>
          <h1 className={styles.heading}>System Status &amp; Cluster Statistics</h1>
          <p className={styles.sub}>
            Live telemetry from Prometheus &amp; archive services · Updated: {updatedText}
          </p>
        </div>
        <div className={styles.topActions}>
          <span className={`${styles.pill} ${stateClass(overall)}`} data-testid="overall-status-pill">
            <span className={styles.dot} />
            {overall}
          </span>
          <button
            type="button"
            className={styles.refreshBtn}
            onClick={() => {
              void healthQuery.refetch()
              void statsQuery.refetch()
            }}
          >
            Refresh
          </button>
        </div>
      </div>

      {/* Services */}
      <section>
        <h2 className={styles.sectionTitle}>Services</h2>
        <div className={styles.grid}>
          {health && (
            <div className={styles.card}>
              <div className={styles.cardHeader}>
                <span className={styles.cardLabel}>Public Search API</span>
                <span className={`${styles.pill} ${stateClass(health.status)}`}>
                  <span className={styles.dot} />
                  {health.status}
                </span>
              </div>
              <div className={styles.cardDetail}>
                Queue: {health.queue.jobs} / {health.queue.cap} active jobs
              </div>
            </div>
          )}
          {(stats?.services ?? []).map((svc) => (
            <div key={svc.id} className={styles.card}>
              <div className={styles.cardHeader}>
                <span className={styles.cardLabel}>{svc.label}</span>
                <span className={`${styles.pill} ${stateClass(svc.status)}`}>
                  <span className={styles.dot} />
                  {svc.status}
                </span>
              </div>
              {svc.detail && <div className={styles.cardDetail}>{svc.detail}</div>}
            </div>
          ))}
        </div>
      </section>

      {/* Query Statistics (owner-only, gated by Cognito owner JWT in /api/health) */}
      {ownerQueries && (
        <section data-testid="owner-query-stats">
          <h2 className={styles.sectionTitle}>Query Statistics (Owner)</h2>
          <div className={styles.grid}>
            <div className={styles.card}>
              <span className={styles.cardLabel}>Queries (24h)</span>
              <span className={styles.cardValue}>{fmtInt(ownerQueries.last_24h)}</span>
              <span className={styles.cardDetail}>
                7d: {fmtInt(ownerQueries.last_7d)} · Total: {fmtInt(ownerQueries.total_logged)}
              </span>
            </div>
            <div className={styles.card}>
              <span className={styles.cardLabel}>Median Latency (24h)</span>
              <span className={styles.cardValue}>{fmtMs(ownerQueries.p50_ms_24h)}</span>
              <span className={styles.cardDetail}>
                Avg: {fmtMs(ownerQueries.avg_ms_24h)} · p95: {fmtMs(ownerQueries.p95_ms_24h)}
              </span>
            </div>
            <div className={styles.card}>
              <span className={styles.cardLabel}>Access Tiers (24h)</span>
              <span className={styles.cardValue}>{fmtInt(ownerQueries.by_tier_24h.public ?? 0)} public</span>
              <span className={styles.cardDetail}>
                Authenticated: {fmtInt(ownerQueries.by_tier_24h.authenticated ?? 0)}
              </span>
            </div>
            <div className={styles.card}>
              <span className={styles.cardLabel}>Policy Gating (24h)</span>
              <span className={styles.cardValue}>{fmtInt(ownerQueries.blocked_24h)} gated</span>
              <span className={styles.cardDetail}>
                Flagged (all tiers): {fmtInt(ownerQueries.flagged_24h)}
              </span>
            </div>
          </div>

          {hourly.length > 0 && (
            <div className={styles.chartWrap}>
              <div className={styles.chartHeading}>Hourly query volume (last 24h, UTC)</div>
              <svg
                className={styles.chartSvg}
                viewBox={`0 0 ${hourly.length * 10} 100`}
                preserveAspectRatio="none"
                role="img"
                aria-label="Hourly query volume over the last 24 hours"
              >
                {hourly.map((b, idx) => {
                  const h = Math.max(2, Math.round((b.count / maxHourly) * 96))
                  return (
                    <rect
                      key={b.hour}
                      className={styles.chartRect}
                      x={idx * 10 + 1}
                      y={100 - h}
                      width={8}
                      height={h}
                      rx={1}
                    >
                      <title>{`${b.hour}: ${b.count} queries`}</title>
                    </rect>
                  )
                })}
              </svg>
              <div className={styles.chartLegend}>
                <span>{hourly[0]?.hour}</span>
                <span>Peak: {fmtInt(maxHourly)} / hr</span>
                <span>{hourly[hourly.length - 1]?.hour}</span>
              </div>
            </div>
          )}

          {ownerQueries.by_region_24h.length > 0 && (
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>Region (24h)</th>
                    <th className={styles.num}>Queries</th>
                  </tr>
                </thead>
                <tbody>
                  {ownerQueries.by_region_24h.map((r) => (
                    <tr key={r.region}>
                      <td>{r.region}</td>
                      <td className={styles.num}>{fmtInt(r.count)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {stats ? (
        <>
          {/* Corpus Inventory */}
          <section>
            <h2 className={styles.sectionTitle}>Corpus &amp; Index Inventory</h2>
            <div className={styles.grid}>
              <div className={styles.card}>
                <span className={styles.cardLabel}>Public Corpus Map</span>
                <span className={styles.cardValue}>{fmtInt(stats.corpus.public_documents)} docs</span>
                <span className={styles.cardDetail}>
                  {fmtInt(stats.corpus.public_pages)} pages · Generation {stats.corpus.map_generation ?? '—'}
                </span>
              </div>
              <div className={styles.card}>
                <span className={styles.cardLabel}>Text + BM25 Index</span>
                <span className={styles.cardValue}>{fmtInt(stats.corpus.text_chunks)}</span>
                <span className={styles.cardDetail}>EmbeddingGemma 2 (768d) + BM25 chunks</span>
              </div>
              <div className={styles.card}>
                <span className={styles.cardLabel}>Visual Page Index</span>
                <span className={styles.cardValue}>
                  {fmtInt(stats.corpus.pooled_pages ?? stats.corpus.visual_pages)}
                </span>
                <span className={styles.cardDetail}>ColQwen3 multi-vector pages (NVMe pooled)</span>
              </div>
              <div className={styles.card}>
                <span className={styles.cardLabel}>Index Optimizers</span>
                <span className={styles.cardValue}>{stats.corpus.running_optimizations ?? 0} running</span>
                <span className={styles.cardDetail}>
                  Collections green: {fmtInt(stats.corpus.collections_green)} /{' '}
                  {fmtInt(stats.corpus.collections_total)}
                </span>
              </div>
            </div>
          </section>

          {/* Cluster Nodes */}
          <section>
            <h2 className={styles.sectionTitle}>Cluster Compute Telemetry</h2>
            <div className={styles.nodeGrid}>
              {stats.nodes.map((node) => {
                const memPct =
                  node.mem_used_gb != null && node.mem_total_gb
                    ? (node.mem_used_gb / node.mem_total_gb) * 100
                    : null
                return (
                  <div key={node.role} className={styles.card}>
                    <div className={styles.cardHeader}>
                      <strong>{node.role}</strong>
                      <span className={`${styles.pill} ${stateClass(node.up ? 'online' : 'offline')}`}>
                        <span className={styles.dot} />
                        {node.up ? 'online' : 'offline'}
                      </span>
                    </div>
                    <div className={styles.metricRow}>
                      <span className={styles.metricKey}>CPU utilization</span>
                      <span>
                        {fmtPct(node.cpu_busy_pct)}
                        {node.load_1m != null && node.cpu_cores != null
                          ? ` (load ${node.load_1m.toFixed(1)} / ${node.cpu_cores} cores)`
                          : ''}
                      </span>
                    </div>
                    <ProgressBar pct={node.cpu_busy_pct} label={`${node.role} CPU utilization`} />
                    <div className={styles.metricRow}>
                      <span className={styles.metricKey}>Memory used</span>
                      <span>
                        {fmtGb(node.mem_used_gb)} / {fmtGb(node.mem_total_gb)} ({fmtGb(node.mem_avail_gb)}{' '}
                        avail)
                      </span>
                    </div>
                    <ProgressBar pct={memPct} label={`${node.role} memory utilization`} />
                    <div className={styles.metricRow}>
                      <span className={styles.metricKey}>Swap</span>
                      <span>
                        {fmtGb(node.swap_used_gb)} / {fmtGb(node.swap_total_gb)}
                      </span>
                    </div>
                    <div className={styles.metricRow}>
                      <span className={styles.metricKey}>Disk I/O</span>
                      <span>
                        R {node.disk_read_mbs != null ? `${node.disk_read_mbs.toFixed(1)} MB/s` : '—'} · W{' '}
                        {node.disk_write_mbs != null ? `${node.disk_write_mbs.toFixed(1)} MB/s` : '—'}
                      </span>
                    </div>
                    <div className={styles.metricRow}>
                      <span className={styles.metricKey}>Uptime</span>
                      <span>{fmtUptime(node.uptime_seconds)}</span>
                    </div>
                    {node.gpus && node.gpus.length > 0 && (
                      <div className={styles.gpuBox}>
                        {node.gpus.map((g, i) => (
                          <div key={`${g.name}-${i}`} className={styles.metricRow}>
                            <span className={styles.metricKey}>{g.name}</span>
                            <span>
                              {fmtPct(g.util_pct)} · {fmtGb(g.mem_used_gb)}/{fmtGb(g.mem_total_gb)}
                              {g.temp_c != null ? ` · ${Math.round(g.temp_c)}°C` : ''}
                              {g.power_w != null ? ` · ${Math.round(g.power_w)}W` : ''}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </section>
        </>
      ) : (
        <p className={styles.empty}>
          {statsQuery.isPending
            ? 'Loading cluster telemetry…'
            : 'Detailed cluster telemetry snapshot is not published yet.'}
        </p>
      )}
    </div>
  )
}
