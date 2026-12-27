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
  missing_document: 'Missing document', empty_document: 'Empty document',
  missing_results: 'Missing results', broken_link: 'Broken link',
  unsupported_link: 'Unverified link', unreadable_document: 'Unreadable document',
  inventory_unavailable: 'Tree unavailable', link_limit: 'Link check limited',
}
const rank = { error: 0, warning: 1, info: 2 }
const pageSize = 50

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
      {counts.scanned} of {counts.experiments} experiments scanned · {counts.affected} with findings
    </p>
    {incomplete && <p className="health-note" role="alert">Partial report. Some files, links or experiments could not be checked, or a scan limit was reached.</p>}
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
          <ul>{visible.slice(0, limit).map(({ experiment_id: id, commit, severity, message, url, path, line, target }, i) =>
            <li key={i}>
              <span className="health-level" data-level={severity}>{severity}</span>
              <div>
                <strong>{id}</strong> <code className="muted" title={commit}>{commit.slice(0, 10)}</code>
                <p>{message} {target && <code>{target}</code>}</p>
                {url && nodes.has(id) && <a href={url} target="_blank" rel="noopener noreferrer">Open {path} at line {line}</a>}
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
  const [version, setVersion] = useState(0)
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
        const result = await api.audit(signal)
        if (!signal.aborted) setReport(result)
      } catch (reason) {
        if (!signal.aborted) setError(toApiError(reason).message || 'Could not scan this repository.')
      }
    })
    return () => controller.abort()
  }, [version])
  return <dialog className="health" ref={dialog} aria-labelledby="health-title"
    onCancel={event => { event.preventDefault(); onClose() }} onKeyDown={event => event.stopPropagation()}>
    <header>
      <div>
        <h2 id="health-title">Research health</h2>
        <p className="muted">{repository} · Documents, results and local links at committed branch tips</p>
      </div>
      <button disabled={!report && !error} onClick={() => {
        setReport(undefined); setError(''); setVersion(version + 1)
      }}>Rescan</button>
      <button onClick={onClose}>Close</button>
    </header>
    {error ? <p className="health-note" role="alert">{error}</p>
      : !report ? <p role="status" className="health-summary">Checking experiments…</p>
      : <Report report={report} graph={graph} onInspect={onInspect} />}
  </dialog>
}
