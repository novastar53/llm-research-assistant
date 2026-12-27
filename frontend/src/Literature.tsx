import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { api, toApiError } from './api'
import type { Citation, Graph, LiteratureReport, Paper } from './types'
import type { LiteratureScan } from './useLiterature'
import { fileLink } from './workspace'
import './literature.css'

interface Props {
  graph: Graph
  scan: LiteratureScan
  onConnections: (paper: Paper) => void
  repository: string
  initial?: string
  onClose: () => void
  onInspect: (id: string, commit: string) => void
  onHighlight: (paper: Paper) => void
}

const labels = { explicit: 'Declared', unspecified: 'Unspecified', review: 'Needs review' }

function experimentCount(paper: Paper) {
  return new Set(paper.references.map(ref => ref.experiment_id)).size
}

function Artifacts({ id, commit }: { id: string; commit: string }) {
  const [paths, setPaths] = useState<string[]>()
  const [error, setError] = useState('')
  const [limit, setLimit] = useState(12)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    queueMicrotask(async () => {
      if (signal.aborted) return
      try {
        const listing = await api.files(id, commit, signal)
        if (signal.aborted) return
        if (listing.commit !== commit) throw new Error('Requested revision unavailable.')
        setPaths(listing.files.filter(f => f.kind === 'file' &&
          (f.path === 'experiment.md' || f.path === 'blog.md' || f.path.startsWith('results/')))
          .map(f => f.path).sort())
      } catch (reason) {
        if (!signal.aborted) setError(toApiError(reason).message)
      }
    })
    return () => controller.abort()
  }, [id, commit])
  if (error) return <p role="alert" className="error">{error}</p>
  if (!paths) return <p role="status">Loading file list…</p>
  if (!paths.length) return <p className="muted">No journal, blog or results at this revision.</p>
  return <div className="lit-links lit-artifacts">
    {paths.slice(0, limit).map(path => path.toLowerCase().endsWith('.pdf')
      ? <a key={path} href={api.pdfUrl(id, commit, path)} download>Download {path}</a>
      : <a key={path} href={fileLink(id, commit, path)} target="_blank" rel="noopener noreferrer">{path}</a>)}
    {paths.length > limit && <button onClick={() => setLimit(limit + 12)}>More files</button>}
  </div>
}

function CitationRow({ entry, tip, onInspect }: { entry: Citation; tip?: string; onInspect: Props['onInspect'] }) {
  const { experiment_id: id, commit, status } = entry
  const [expanded, setExpanded] = useState(false)
  return <article>
    <div className="lit-row">
      <button className="lit-pin" disabled={!tip} title={'Inspect ' + commit} onClick={() => onInspect(id, commit)}>
        {id} <code>{commit.slice(0, 8)}</code>
      </button>
      {!tip ? <span className="lit-warning">Experiment unavailable. Refresh and rescan.</span>
        : tip !== commit && <span className="muted">Snapshot differs from current tip</span>}
      {entry.label && <span className="muted">{entry.label}</span>}
      <span className="lit-status" data-status={status}>
        {status === 'explicit' ? entry.roles.join(' · ') : labels[status]}
      </span>
    </div>
    {entry.issues.length > 0 && <p className="lit-warning">{entry.issues.join(' · ')}</p>}
    <p>{entry.excerpt}</p>
    <div className="lit-row lit-links">
      {tip && entry.url && <a href={entry.url} target="_blank" rel="noopener noreferrer">references.md · L{entry.line}</a>}
      {entry.links.map(link => <a key={link} href={link} target="_blank" rel="noopener noreferrer">
        {link.replace('https://arxiv.org/abs/', 'arXiv ').replace('https://doi.org/', 'DOI ')}
      </a>)}
      {tip && entry.pdfs.map(path => <a key={path} href={api.pdfUrl(id, commit, path)} download>
        Download {path}
      </a>)}
    </div>
    <button className="lit-files" disabled={!tip} aria-expanded={!!tip && expanded} onClick={() => setExpanded(!expanded)}>
      {tip && expanded ? '▾' : '▸'} Journal, blog and results
    </button>
    {tip && expanded && <Artifacts id={id} commit={commit} />}
  </article>
}

function Library({ report, graph, initial, onInspect, onHighlight, onConnections }: Props & { report: LiteratureReport }) {
  const [selected, select] = useState(initial)
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('')
  const [audit, setAudit] = useState(false)
  const { papers, counts, problems } = report
  // The scan can outlive a branch. Only existing experiments can be inspected or shared.
  const tips = useMemo(() => new Map(graph.nodes.map(n => [n.manifest.id, n.commit])), [graph])
  const filtered = useMemo(() => {
    const term = query.trim().toLowerCase()
    return papers.filter(paper => paper.references.some(ref =>
      (!status || status === ref.status) && (!term || [
        paper.title, ref.title, ref.label, ref.experiment_id, ref.excerpt,
        ...ref.identifiers, ...ref.roles, ...ref.pdfs,
      ].some(value => value.toLowerCase().includes(term))),
    ))
  }, [papers, query, status])
  const paper = filtered.find(item => item.id === selected) ?? filtered[0]
  const findings = useMemo(() => papers.flatMap(item =>
    item.references.filter(entry => entry.status !== 'explicit').map(entry => ({ item, entry }))),
  [papers])
  const [limit, setLimit] = useState(() => Math.max(60, papers.findIndex(p => p.id === initial) + 1))
  const list = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    list.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView?.({ block: 'nearest' })
  }, [audit, paper])
  const [auditLimit, setAuditLimit] = useState(60)
  return <>
    <div className="lit-row lit-summary">
      <button aria-pressed={!audit} onClick={() => setAudit(false)}>Library · {counts.papers}</button>
      <button aria-pressed={audit} onClick={() => setAudit(true)}>Audit · {findings.length + problems.length}</button>
      <span className="muted">{counts.experiments} experiments · {counts.references} entries</span>
      <span>{counts.explicit} declared · {counts.unspecified} unspecified · {counts.review} need review</span>
    </div>
    {report.incomplete && <div className="lit-warning" role="status">
      Partial scan. Some files or entries exceeded a limit or could not be read.
    </div>}
    {audit ? <section className="lit-audit">
      <h3>Bibliography audit</h3>
      <p className="muted">Review these entries in the original revision. Unspecified references can stay as they are.</p>
      {problems.map(({ experiment_id: id, commit, reason }) =>
        <div className="lit-row lit-problem" key={id + reason}>
          <button disabled={!tips.has(id)} onClick={() => onInspect(id, commit)}>{id} · {commit.slice(0, 8)}</button>
          {!tips.has(id) && <span className="lit-warning">Experiment unavailable. Refresh and rescan.</span>}
          <span>{reason}</span>
        </div>)}
      {findings.slice(0, auditLimit).map(({ item, entry }) =>
        <div className="lit-row lit-problem" key={[item.id, entry.experiment_id, entry.line, entry.excerpt].join('/')}>
          <button onClick={() => {
            select(item.id); setAudit(false); setQuery(''); setStatus('')
            setLimit(Math.max(60, papers.indexOf(item) + 1))
          }}>{item.title}</button>
          <span>{entry.experiment_id} · {entry.issues.join(' · ') || labels[entry.status]}</span>
        </div>)}
      {findings.length > auditLimit && <button onClick={() => setAuditLimit(auditLimit + 60)}>More findings</button>}
      {!findings.length && !problems.length && <p>No findings in the scanned entries.</p>}
    </section> : <div className="lit-body">
      <section className="lit-list">
        <div className="lit-search">
          <input type="search" placeholder="Title, author, ID, experiment or role" aria-label="Search literature"
            value={query} onChange={e => { setQuery(e.target.value); setLimit(60) }} />
          <div className="lit-row">
            <select aria-label="Relationship status" value={status}
              onChange={e => { setStatus(e.target.value); setLimit(60) }}>
              <option value="">All entries</option>
              {Object.entries(labels).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
            </select>
            <span role="status" className="muted">{filtered.length} of {papers.length}</span>
          </div>
        </div>
        <div className="lit-titles" ref={list}>
          {filtered.slice(0, limit).map(item => {
            const n = experimentCount(item)
            return <button key={item.id} aria-pressed={item === paper} onClick={() => select(item.id)}>
              <strong>{item.title}</strong>
              <small>{n} experiment{n === 1 ? '' : 's'}
                {item.references.some(r => r.status === 'review') && ' · Needs review'}</small>
            </button>
          })}
          {filtered.length > limit && <button onClick={() => setLimit(limit + 60)}>Show more</button>}
        </div>
      </section>
      {paper ? <section className="lit-detail" key={paper.id}>
        <div className="lit-row">
          <h3>{paper.title}</h3>
          <button onClick={() => onConnections(paper)}>View connections</button>
          <button onClick={() => onHighlight(paper)}>Highlight on graph</button>
        </div>
        <p className="muted">All entries for this source. Relationships describe declared use and do not establish a successful replication.</p>
        {paper.references.map(ref =>
          <CitationRow key={[ref.experiment_id, ref.commit, ref.line, ref.pdfs[0]].join('/')} entry={ref}
            tip={tips.get(ref.experiment_id)} onInspect={onInspect} />)}
      </section> : <section className="lit-detail"><p>{papers.length
        ? 'No matching references.' : 'No sources found. Open Audit to check for missing bibliographies.'}</p></section>}
    </div>}
  </>
}

export function Literature(props: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { report, error, rescan } = props.scan
  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  return <dialog className="literature" ref={dialog} aria-labelledby="lit-heading"
    onCancel={event => { event.preventDefault(); props.onClose() }}
    onKeyDown={event => event.stopPropagation()}>
    <header className="lit-row">
      <h2 id="lit-heading">Literature <span className="muted">/ {props.repository}</span></h2>
      <button disabled={!report && !error} onClick={rescan}>Rescan</button>
      <button onClick={props.onClose}>Close</button>
    </header>
    {error ? <p role="alert" className="error">{error}</p> : report
      ? <Library report={report} {...props} /> : <p role="status">Reading committed references…</p>}
  </dialog>
}
