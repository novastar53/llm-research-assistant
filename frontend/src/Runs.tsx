import { useEffect, useState } from 'react'

import { api, toApiError } from './api'
import type { RunHistory, RunSummary } from './types'

function timing(run: RunSummary, checked: number) {
  const start = Date.parse(run.start_at ?? '')
  if (!Number.isFinite(start)) return 'Start unavailable'
  const end = run.state === 'running' ? checked : Date.parse(run.finish_at ?? '')
  const seconds = Math.floor((end - start) / 1000)
  const duration = seconds >= 0
    ? ` · ${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m ${seconds % 60}s` : ''
  return new Date(start).toLocaleString() + duration
}

interface Props {
  id: string
  commit: string
  onInspect: (source: string) => void
}

export function Runs({ id, commit, onInspect }: Props) {
  const [open, setOpen] = useState(false)
  const [current, setCurrent] = useState(false)
  const [data, setData] = useState<RunHistory | null>(null)
  const [error, setError] = useState('')
  const [checked, setChecked] = useState(0)
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    const { signal } = controller
    let pending = false
    let timer: number | undefined
    async function poll() {
      if (document.hidden || pending || signal.aborted) return
      window.clearTimeout(timer)
      pending = true
      setBusy(true)
      try {
        const history = await api.runs(id, signal)
        if (signal.aborted) return
        setData(history)
        setChecked(Date.now())
        setError('')
      } catch (err) {
        if (!signal.aborted) setError(toApiError(err).message)
      } finally {
        pending = false
        if (!signal.aborted) {
          setBusy(false)
          timer = window.setTimeout(poll, 30000)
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
  }, [id, open, refresh])

  const rows = data?.runs.filter(run => !current || run.source_commit === commit)
    .sort((a, b) => (b.start_at ?? '').localeCompare(a.start_at ?? ''))
  return (
    <section className="runs">
      <button aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? '▾' : '▸'} Runs · rex
      </button>
      {open && <>
        <div className="runs__tools">
          <label><input type="checkbox" checked={current} onChange={e => setCurrent(e.target.checked)} />
            This revision only</label>
          <button disabled={busy} onClick={() => setRefresh(n => n + 1)}>
            {busy ? 'Checking…' : 'Refresh runs'}
          </button>
        </div>
        <div className="muted">Checks every 30s while visible
          {checked > 0 && <> · Last success {new Date(checked).toLocaleTimeString()}</>}
        </div>
        {error && <p role="status" className="error">{data && 'Stale results. '}{error}</p>}
        {!!data?.unverified_count && <p role="status">
          {data.unverified_count} repository records could not be verified. History may be incomplete.
        </p>}
        {rows?.length === 0 && <p>No verified runs for this {current ? 'revision' : 'experiment'}.</p>}
        {rows?.map(run => (
          <article key={run.run_id} className="runs__row">
            <div><strong>{run.state || 'unknown'}</strong>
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
