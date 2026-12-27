import { useLayoutEffect, useRef, useState } from 'react'

import { Discovery, elapsed, useRunPage, type useRunMonitor } from './Runs'
import type { RepositoryRun } from './types'
import './runDashboard.css'

export interface RunIndicator {
  running: number
  failed: number
  label: string
}

export function runIndicators(runs: RepositoryRun[], checked: number, stale: boolean) {
  const counts = new Map<string, RunIndicator>()
  const overdueIds = new Set<string>()
  for (const { experiment_id, state, stale: overdue } of runs) {
    if (state !== 'running' && state !== 'failed') continue
    const row = counts.get(experiment_id) ?? { running: 0, failed: 0, label: '' }
    if (overdue) overdueIds.add(experiment_id)
    row[state]++
    counts.set(experiment_id, row)
  }
  for (const [id, row] of counts) {
    row.label = (stale || overdueIds.has(id) ? 'Stale · ' : '') + 'rex snapshot · ' + new Date(checked).toLocaleString()
      + ' · ' + row.running + ' running · ' + row.failed + ' failed across all commits'
  }
  return counts
}

function LogCommand({ id }: { id: string | null }) {
  const [feedback, setFeedback] = useState('')
  // Only copy identifiers accepted by rex v0.1.0 into a shell command.
  if (!id || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,78}$/.test(id)) return <>—</>
  const command = 'rex stream ' + id
  return <button title={command} onClick={async () => {
    try {
      await navigator.clipboard.writeText(command)
      setFeedback('Copied')
    } catch {
      setFeedback(command)
    }
  }}>{feedback || 'Copy command'}</button>
}

type Monitor = ReturnType<typeof useRunMonitor<RepositoryRun>>

interface Props {
  repository: string
  monitor: Monitor
  onClose: () => void
  onInspect: (id: string, commit: string) => void
}

const active = new Set(['preparing', 'launching', 'running'])

function start(run: RepositoryRun) {
  const time = Date.parse(run.start_at ?? '')
  return Number.isFinite(time) ? time : null
}

function Filter({ label, values, value, change }: {
  label: string
  values: string[]
  value: string
  change: (value: string) => void
}) {
  // Keep a selected option visible even if it disappears on a refresh.
  const choices = new Set(values)
  if (value) choices.add(value)
  return <label>{label}
    <select value={value} onChange={event => change(event.target.value)}>
      <option value="">All</option>
      {[...choices].sort().map(choice => <option key={choice}>{choice}</option>)}
    </select>
  </label>
}

export function RunDashboard({ repository, monitor, onClose, onInspect }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [experiment, setExperiment] = useState('')
  const [worker, setWorker] = useState('')
  const [state, setState] = useState('')
  const [search, setSearch] = useState('')
  const query = search.trim().toLowerCase()
  const { data, checked, busy, refresh, error } = monitor
  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])

  const runs = data?.runs ?? []
  const counts = new Map(['running', 'completed', 'failed', 'interrupted', 'unknown'].map(key => [key, 0]))
  for (const run of runs) {
    const key = run.state || 'unknown'
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  const rows = runs.filter(row =>
    (!query || [row.run_id, row.experiment_id, row.source_commit, row.host]
      .some(value => value?.toLowerCase().includes(query)))
    && (!experiment || experiment === row.experiment_id)
    && (!worker || worker === (row.host || 'Unknown worker'))
    && (!state || state === (row.state || 'unknown')),
  ).sort((a, b) =>
    Number(active.has(b.state ?? '')) - Number(active.has(a.state ?? ''))
    || (start(b) ?? -Infinity) - (start(a) ?? -Infinity)
    || (a.run_id ?? '').localeCompare(b.run_id ?? ''))

  const { visible, controls, page } = useRunPage(rows, JSON.stringify([experiment, worker, state, query]))
  return <dialog className="run-dashboard" ref={dialog} aria-labelledby="run-title"
    onCancel={event => { event.preventDefault(); onClose() }}
    onKeyDown={event => event.stopPropagation()}>
    <header>
      <h2 id="run-title">Runs <span className="muted">/ {repository}</span></h2>
      <button onClick={() => refresh(visible)} disabled={busy}
        title="Recheck visible runs, including finished runs">{busy ? 'Checking…' : 'Refresh runs'}</button>
      <button onClick={onClose}>Close</button>
    </header>
    <div className="run-dashboard__meta muted">
      Read-only · Checks active runs every 30s · Refresh runs also rechecks this page
      {checked > 0 && <> · Last success {new Date(checked).toLocaleString()}</>}
    </div>
    {error && <p role="alert" className="error">{data && 'Stale results. '}{error}</p>}
    {!!data?.unverified_count && <p className="run-dashboard__warning" role="status">
      {data.unverified_count} unverified · Some workers or records could not be checked.
      These runs are excluded from counts.
    </p>}
    <Discovery data={data} busy={busy} refresh={refresh} />
    {data && <>
      <div className="run-dashboard__totals">
        <strong>{runs.length} verified</strong>
        {[...counts].map(([key, count]) =>
          <span data-state={count ? key : undefined} key={key}>{count} {key}</span>)}
      </div>
      <div className="run-dashboard__filters">
        <input type="search" aria-label="Search runs" placeholder="Run ID, experiment, worker or commit"
          value={search} onChange={event => setSearch(event.target.value)} />
        <Filter label="Experiment" values={runs.map(r => r.experiment_id)} value={experiment} change={setExperiment} />
        <Filter label="Worker" values={runs.map(r => r.host || 'Unknown worker')} value={worker} change={setWorker} />
        <Filter label="State" values={runs.map(r => r.state || 'unknown')} value={state} change={setState} />
        <button disabled={!experiment && !worker && !state && !search}
          onClick={() => { setExperiment(''); setWorker(''); setState(''); setSearch('') }}>Clear filters</button>
        <span className="muted" role="status">{rows.length} of {runs.length} runs</span>
      </div>
      {rows.length === 0 ? <p>{data.pending_count ? 'No matching runs discovered yet.'
            : runs.length ? 'No runs match these filters.' : 'No verified runs in this repository.'}</p>
        : <div key={page} className="run-dashboard__table" tabIndex={0}>
          <table aria-label="Verified runs">
            <thead><tr>
              <th>Experiment / Run ID</th><th>State</th><th>Worker</th><th>Started</th>
              <th>Elapsed</th><th>Source commit</th><th>Terminal logs</th>
            </tr></thead>
            <tbody>{visible.map(run => {
              const time = start(run)
              return <tr key={run.run_id}>
                <td><strong>{run.experiment_id}</strong><code>{run.run_id}</code></td>
                <td><strong data-state={run.state}>{run.state || 'unknown'}</strong>
                  {run.stale && <div className="muted">Stale</div>}
                  {run.exit_status !== null && <div className="muted">Exit {run.exit_status}</div>}</td>
                <td>{run.host || 'Unknown worker'}</td>
                <td>{time === null ? '—' : new Date(time).toLocaleString()}</td>
                <td>{elapsed(run, checked) || '—'}</td>
                <td><button className="mono" title={'Inspect ' + run.source_commit}
                  onClick={() => onInspect(run.experiment_id, run.source_commit)}>
                  {run.source_commit.slice(0, 12)}
                </button></td>
                <td><LogCommand id={run.run_id} /></td>
              </tr>
            })}</tbody>
          </table>
        </div>}
      {controls}
    </>}
  </dialog>
}
