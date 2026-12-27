import { useCallback, useEffect, useRef, useState } from 'react'

import { api, ApiClientError, toApiError } from './api'
import type { RunHistory, RunSummary } from './types'

export function elapsed(run: RunSummary, checked: number) {
  if (run.stale) return ''
  const start = Date.parse(run.start_at ?? '')
  if (!Number.isFinite(start)) return ''
  const end = run.state === 'running' ? checked : Date.parse(run.finish_at ?? '')
  const seconds = Math.floor((end - start) / 1000)
  const duration = seconds >= 0
    ? `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m ${seconds % 60}s` : ''
  return duration
}

function timing(run: RunSummary, checked: number) {
  const start = Date.parse(run.start_at ?? '')
  if (!Number.isFinite(start)) return 'Start unavailable'
  return [new Date(start).toLocaleString(), elapsed(run, checked)].filter(Boolean).join(' · ')
}

export function useRunMonitor<T extends RunSummary>(
  open: boolean, load: (signal: AbortSignal, recheck?: string[]) => Promise<RunHistory<T>>,
) {
  const [data, setData] = useState<RunHistory<T> | null>(null)
  const [error, setError] = useState('')
  const [checked, setChecked] = useState(0)
  const [busy, setBusy] = useState(false)
  const requested = useRef<string[]>([])
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    const { signal } = controller
    let ids = requested.current
    requested.current = []
    let pending = false
    let timer: number | undefined
    async function poll() {
      if (document.hidden || pending || signal.aborted) return
      window.clearTimeout(timer)
      let delay = 30000
      pending = true
      setBusy(true)
      try {
        const history = await load(signal, ids)
        ids = []
        if (signal.aborted) return
        setData(history)
        setChecked(Date.now())
        setError('')
      } catch (err) {
        // Closing another monitor can leave an inspection finishing on the server.
        if (err instanceof ApiClientError && err.status === 429) {
          delay = 3000
        } else {
          ids = []
        }
        if (!signal.aborted) setError(toApiError(err).message)
      } finally {
        pending = false
        if (!signal.aborted) {
          setBusy(false)
          timer = window.setTimeout(poll, delay)
        }
      }
    }
    void poll()
    document.addEventListener('visibilitychange', poll)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', poll)
    }
  }, [load, open, refresh])

  return {
    data, checked, error, busy,
    refresh: (rows: RunSummary[] = []) => {
      requested.current = rows.flatMap(run => run.run_id ? [run.run_id] : [])
      setRefresh(n => n + 1)
    },
  }
}

const PAGE_SIZE = 20

export function useRunPage<T extends RunSummary>(rows: T[], filters: string) {
  const [position, setPosition] = useState({ filters, page: 0 })
  const pages = Math.ceil(rows.length / PAGE_SIZE)
  const page = position.filters === filters ? Math.max(0, Math.min(position.page, pages - 1)) : 0
  useEffect(() => {
    if (position.filters !== filters || position.page !== page) setPosition({ filters, page })
  }, [position, filters, page])
  const visible = rows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)
  const controls = pages > 1 && <nav className="runs-pages" aria-label="Run pages">
    <button disabled={!page} onClick={() => setPosition({ filters, page: page - 1 })}>Previous</button>
    <span>Page {page + 1} of {pages}</span>
    <button disabled={page + 1 >= pages} onClick={() => setPosition({ filters, page: page + 1 })}>Next</button>
  </nav>
  return { visible, controls, page }
}

export function Discovery({ data, busy, refresh }: {
  data: RunHistory | null
  busy: boolean
  refresh: () => void
}) {
  return <>
    {!!data?.pending_count && <div className="runs-discovery" role="status">
      {data.pending_count} repository records awaiting inspection. Counts and search are partial.
      <button disabled={busy} onClick={() => refresh()}>Check next batch</button>
    </div>}
    {!!data?.overflow_count && <p role="status" className="error">
      {data.overflow_count} records exceed the Explorer cache limit. Use the CLI for a full listing.
    </p>}
  </>
}

interface Props {
  id: string
  paused?: boolean
  commit: string
  onInspect: (source: string) => void
}

export function Runs({ id, commit, onInspect, paused }: Props) {
  const [open, setOpen] = useState(false)
  const [current, setCurrent] = useState(false)
  const load = useCallback((signal: AbortSignal, ids?: string[]) => api.runs(id, signal, ids), [id])
  const monitor = useRunMonitor(open && !paused, load)
  const { data, checked, busy } = monitor

  const rows = data?.runs.filter(run => !current || run.source_commit === commit)
    .sort((a, b) => (b.start_at ?? '').localeCompare(a.start_at ?? ''))
  const { visible, controls } = useRunPage(rows ?? [], current ? commit : '')
  return (
    <section className="runs">
      <button aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? '▾' : '▸'} Runs · rex
      </button>
      {open && <>
        <div className="runs__tools">
          <label><input type="checkbox" checked={current} onChange={e => setCurrent(e.target.checked)} />
            This revision only</label>
          <button disabled={busy} onClick={() => monitor.refresh(visible)} title="Recheck visible runs, including finished runs">
            {busy ? 'Checking…' : 'Refresh runs'}
          </button>
        </div>
        <div className="muted">Checks every 30s while visible
          {checked > 0 && <> · Last success {new Date(checked).toLocaleTimeString()}</>}
        </div>
        {monitor.error && <p role="status" className="error">{data && 'Stale results. '}{monitor.error}</p>}
        {!!data?.unverified_count && <p role="status">
          {data.unverified_count} repository records could not be verified. History may be incomplete.
        </p>}
        <Discovery data={data} busy={busy} refresh={monitor.refresh} />
        {controls}
        {rows?.length === 0 && <p>No verified runs for this {current ? 'revision' : 'experiment'}{data?.pending_count ? ' yet.' : '.'}</p>}
        {visible.map(run => (
          <article key={run.run_id} className="runs__row">
            <div><strong>{run.state || 'unknown'}</strong>{run.stale && ' · Stale'}
              {run.exit_status !== null && <> · Exit {run.exit_status}</>}
              {' · '}{run.host || 'Unknown host'}</div>
            <code>{run.run_id}</code>
            <div className="muted">{timing(run, checked)}</div>
            <button title={run.source_commit} onClick={() => onInspect(run.source_commit)}>
              {run.source_commit === commit ? 'Viewing' : 'Inspect'} {run.source_commit.slice(0, 12)}
            </button>
          </article>
        ))}
      </>}
    </section>
  )
}
