import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api, toApiError } from './api'
import type { AuditFinding, Graph, HealthReport } from './types'
import './health.css'

interface Props {
  repository: string
  graph: Graph
  onInspect: (id: string, commit: string) => void
  onClose: () => void
}

const checks: Record<string, string> = {
  journal_behind: 'Results newer than journal', blog_behind: 'Results newer than blog',
  inactive: 'Inactive experiment', parent_advanced: 'Parent advanced',
  unlinked_run: 'Unlinked rex run', history_limited: 'Limited history',
  missing_document: 'Missing document', empty_document: 'Empty document',
  missing_results: 'Missing results', broken_link: 'Broken link',
  unsupported_link: 'Unverified link', unreadable_document: 'Unreadable document',
  inventory_unavailable: 'Tree unavailable', link_limit: 'Link check limited',
}
const rank = { error: 0, warning: 1, info: 2 }
const pageSize = 50

function RunCoverage({ check }: { check: HealthReport['run_check'] }) {
  if (check.status === 'off') return null
  if (check.status === 'unavailable') return <p className="health-note">Could not check rex. Verify the controller and Git origin.</p>
  if (check.status === 'changed') return <p className="health-note">Branches changed during run inspection. Scan with rex again.</p>
  if (check.status === 'replaced') return <p className="health-note">Skipped rex because local Git replacement refs can change the evidence.</p>
  if (!('checked' in check)) return null
  return <p className={check.status === 'partial' ? 'health-note' : 'health-summary'}>
    rex · {check.checked} successful runs checked · {check.pending} pending · {check.unverified} unverified · {check.overflow} over limit
    {check.pending > 0 && ' · Scan with rex again to check the next batch.'}
  </p>
}

function Report({ graph, report, onInspect }: Pick<Props, 'graph' | 'onInspect'> & { report: HealthReport }) {
  const { counts, findings, revisions, incomplete } = report
  const [level, setLevel] = useState<AuditFinding['severity'] | ''>('')
  const [experiment, setExperiment] = useState('')
  const [check, setCheck] = useState('')
  const [limit, setLimit] = useState(pageSize)
  const nodes = useMemo(() => new Map(graph.nodes.map(node => [node.manifest.id, node.commit])), [graph])
  const changed = nodes.size !== counts.experiments ||
    Object.entries(revisions).some(([id, commit]) => nodes.get(id) !== commit)
  const ordered = useMemo(() => [...findings].sort((a, b) =>
    rank[a.severity] - rank[b.severity] || a.experiment_id.localeCompare(b.experiment_id)), [findings])
  const visible = ordered.filter(item => (!level || item.severity === level) &&
    (!experiment || item.experiment_id === experiment) && (!check || item.code === check))
  const levels = [
    ['', 'All findings', findings.length], ['error', 'Errors', counts.errors],
    ['warning', 'Warnings', counts.warnings], ['info', 'Info', counts.info],
  ] as const
  return <>
    <p className="health-summary" role="status">
      {counts.scanned} of {counts.experiments} experiments scanned · {counts.affected} with findings · Inactivity threshold {report.inactive_days} {report.inactive_days === 1 ? 'day' : 'days'}
    </p>
    <RunCoverage check={report.run_check} />
    {incomplete && <p className="health-note" role="alert">Partial report. Some checks were unavailable or reached a scan limit.</p>}
    {changed && <p className="health-note">The graph and report differ. Findings stay pinned to the scanned commits. Refresh the graph and rescan to update.</p>}
    {!!findings.length && <div className="health-controls">
      <div role="group" aria-label="Severity">
        {levels.map(([key, label, count]) => <button key={key} aria-pressed={level === key}
          onClick={() => { setLevel(key); setLimit(pageSize) }}>{label} <strong>{count}</strong></button>)}
      </div>
      <select aria-label="Filter by experiment" value={experiment}
        onChange={event => { setExperiment(event.target.value); setLimit(pageSize) }}>
        <option value="">All experiments</option>
        {[...new Set(findings.map(item => item.experiment_id))].sort().map(id => <option key={id}>{id}</option>)}
      </select>
      <select aria-label="Filter by check" value={check}
        onChange={event => { setCheck(event.target.value); setLimit(pageSize) }}>
        <option value="">All checks</option>
        {[...new Set(findings.map(item => item.code))].sort().map(code =>
          <option key={code} value={code}>{checks[code] ?? code}</option>)}
      </select>
    </div>}
    <div className="health-feed" key={JSON.stringify([experiment, level, check])}>
      {!findings.length ? <p>{!counts.experiments ? 'No experiments in this repository.'
        : incomplete ? 'No findings in the checked portion.' : 'No issues found by these checks.'}</p>
        : !visible.length ? <p>No findings match these filters.</p> : <>
          <ul>{visible.slice(0, limit).map(({ experiment_id: id, commit, severity, message, url, path, line, target,
            evidence_commit: evidence, parent_id: parent, parent_pin: pin, run_id: run }, i) =>
            <li key={i}>
              <span className="health-level" data-level={severity}>{severity}</span>
              <div>
                <strong>{id}</strong> <code className="muted" title={commit}>{commit.slice(0, 10)}</code>
                <p>{message} {target && <code>{target}</code>}</p>
                {run && <p className="muted">Checked <code>results/{run}/</code> and journal links labelled <code>rex:{run}</code>.</p>}
                <div className="health-evidence">
                  {url && nodes.has(id) && <a href={url} target="_blank" rel="noopener noreferrer">
                    Open {path}{line && ' at line ' + line}</a>}
                  {parent && pin && nodes.has(parent) && <button title={pin}
                    onClick={() => onInspect(parent, pin)}>Pinned parent {pin.slice(0, 10)}</button>}
                  {evidence && nodes.has(parent ?? id) && <button title={evidence}
                    onClick={() => onInspect(parent ?? id, evidence)}>
                    {parent ? 'Newer parent' : run ? 'Run source' : 'Results commit'} {evidence.slice(0, 10)}
                  </button>}
                </div>
              </div>
              <button disabled={!nodes.has(id)} onClick={() => onInspect(id, commit)}
                aria-label={'Inspect ' + id + ' at ' + commit.slice(0, 10)}>Inspect</button>
            </li>)}</ul>
          {limit < visible.length && <button onClick={() => setLimit(limit + pageSize)}>Show more ({visible.length - limit} left)</button>}
        </>}
    </div>
  </>
}

export function HealthDashboard({ repository, graph, onInspect, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [days, setDays] = useState('30')
  const [scan, setScan] = useState({ days: 30, runs: false })
  const [report, setReport] = useState<HealthReport>()
  const [error, setError] = useState('')
  useLayoutEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    queueMicrotask(async () => {
      if (signal.aborted) return
      try {
        const result = await api.audit(signal, scan.days, scan.runs)
        if (!signal.aborted) setReport(result)
      } catch (reason) {
        if (!signal.aborted) setError(toApiError(reason).message || 'Could not scan this repository.')
      }
    })
    return () => controller.abort()
  }, [scan])
  const loading = !report && !error
  const validDays = /^\d+$/.test(days) && Number(days) >= 1 && Number(days) <= 3650
  function rescan(runs: boolean) {
    if (loading || !validDays) return
    setReport(undefined)
    setError('')
    setScan({ days: Number(days), runs })
  }
  return <dialog className="health" ref={dialog} aria-labelledby="health-title"
    onCancel={event => { event.preventDefault(); onClose() }} onKeyDown={event => event.stopPropagation()}>
    <header>
      <div>
        <h2 id="health-title">Research health</h2>
        <p className="muted">{repository} · Advisory checks on committed experiment tips</p>
      </div>
      <button onClick={onClose}>Close</button>
    </header>
    <form className="health-scan" onSubmit={event => { event.preventDefault(); rescan(false) }}>
      <label>Inactive after <input type="number" min={1} max={3650} required
        aria-label="Inactivity threshold in days" value={days}
        onChange={event => setDays(event.target.value)} /> days</label>
      <button type="submit" disabled={loading || !validDays}>Rescan</button>
      {graph.monitor_runs && <>
        <button type="button" disabled={loading || !validDays} onClick={() => rescan(true)}>Scan with rex</button>
        <span className="muted">Only the rex scan may contact workers.</span>
      </>}
      {!validDays && <span className="error">Enter 1 to 3650 whole days.</span>}
    </form>
    {error ? <p className="health-note" role="alert">{error}</p>
      : !report ? <p role="status" className="health-summary">{scan.runs ? 'Checking experiments and rex…' : 'Checking experiments…'}</p>
      : <Report report={report} graph={graph} onInspect={onInspect} />}
  </dialog>
}
