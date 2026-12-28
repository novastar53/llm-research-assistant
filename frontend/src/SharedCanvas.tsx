import { useEffect, useMemo, useRef, useState } from 'react'
import { Handle, Position, type NodeProps } from '@xyflow/react'
import { api, ApiClientError } from './api'
import { keyOf, regionId, type Card } from './canvasLayout'
import { experimentLink, route } from './workspace'
import { graphIndex } from './graphIndex'
import type { CanvasLink, CanvasSnapshot, Graph } from './types'
import './sharedCanvas.css'

const repositoryLink = (alias: string) => '/repos/' + encodeURIComponent(alias)
export const fitRepositoryHash = '#fit-repository'

function Region({ data }: NodeProps<Card>) {
  const { alias, color } = data
  const active = alias === route.alias
  const label = <><strong>{alias}</strong><span>{active ? 'Active' : 'Activate'}</span></>
  // Use the same route as the picker so search, polling and agent actions switch together.
  if (active) return <button type="button" className="canvas-region" style={{ borderColor: color }}
    aria-label={'Center repository ' + alias} title={'Zoom to and center ' + alias}>
    {label}
  </button>
  return <a className="canvas-region" style={{ borderColor: color }} draggable={false}
    href={repositoryLink(alias) + fitRepositoryHash} aria-label={'Activate repository ' + alias}
    title={'Center ' + alias + ' and use it for search, live updates and agent commands'}>
    {label}
  </a>
}

function Trial({ data }: NodeProps<Card>) {
  const { manifest, commit } = data.experiment!
  return <div className="canvas-card" style={{ borderTopColor: data.color }}>
    <Handle type="target" position={Position.Left} />
    <Handle type="source" position={Position.Right} />
    <Handle type="source" id="cite" position={Position.Bottom} style={{ left: 29 }} />
    <Handle type="target" id="cited" position={Position.Top} style={{ left: 29 }} />
    <Handle type="source" id="cite-up" position={Position.Top} style={{ left: 169 }} />
    <Handle type="target" id="cited-up" position={Position.Bottom} style={{ left: 169 }} />
    <small>{data.alias} / {manifest.id}</small>
    <strong>{manifest.title}</strong>
    <code>{commit.slice(0, 10)}</code>
  </div>
}

export const canvasTypes = { region: Region, trial: Trial }
const reasons = {
  verified: 'Verified',
  unmatched: 'No matching repository selected',
  ambiguous: 'Multiple selected repositories match',
  same_repository: 'Target is in the same repository',
  unavailable: 'Repository or revision unavailable',
  missing_experiment: 'Experiment missing',
  invalid_revision: 'Commit missing or outside this experiment',
}

function Revision({ alias, id, commit }: { alias: string; id: string; commit: string }) {
  return <a href={experimentLink(id, commit, alias)} title={commit} target="_blank" rel="noopener noreferrer">
    {alias} / {id} <code>@{commit.slice(0, 10)}</code>
  </a>
}

function Reference({ link, historical, fit }: { link: CanvasLink; historical: boolean; fit: () => void }) {
  return <article className="canvas-ref">
    <Revision alias={link.from_alias} id={link.from_id} commit={link.from_commit} />
    <span className="muted">{link.relationship.replaceAll('_', ' ')} ↓</span>
    {link.status === 'verified' && link.target_alias ? <>
      <Revision alias={link.target_alias} id={link.experiment} commit={link.commit} />
      <div><small>{historical ? 'Verified · historical revision' : 'Verified · tip'}</small>
        <button onClick={fit}>Fit pair</button></div>
    </> : <>
      <span title={link.commit}>{link.repository} / {link.experiment} @{link.commit.slice(0, 10)}</span>
      <small className="error">{reasons[link.status]}</small>
    </>}
  </article>
}

const selectionKey = 'explorer:canvas-repositories'
function readSelection(current: string): string[] {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(selectionKey) ?? 'null')
    if (Array.isArray(saved) && saved.every(item => typeof item === 'string') && saved.includes(current)) {
      return [...new Set<string>(saved)]
    }
  } catch { /* Browser storage is optional. */ }
  return [current]
}

// The active graph stays at the origin. Extra regions follow selection order.
export function useCanvas(aliases: string[], current: string, graph: Graph | null) {
  const [selection, setSelection] = useState(() => readSelection(current))
  const visible = useMemo(() => !aliases.includes(current) ? [] :
    [current, ...selection.filter(alias => alias !== current && aliases.includes(alias))], [aliases, selection, current])
  useEffect(() => {
    if (!visible.length) return
    try { sessionStorage.setItem(selectionKey, JSON.stringify(visible)) } catch { /* In-memory only. */ }
  }, [visible])
  const [result, setResult] = useState<{
    visible: string[]; graph: Graph; snapshot?: CanvasSnapshot; error?: string
  }>()
  useEffect(() => {
    if (visible.length < 2 || !graph) {
      setResult(undefined)
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function read(active: Graph, retries = 3) {
      try {
        const snapshot = await api.canvas(visible, signal)
        if (signal.aborted) return
        const first = snapshot.repositories[0]
        const index = graphIndex(active)
        if (!first || first.alias !== current || !('graph' in first) ||
          first.graph.nodes.length !== index.size ||
          first.graph.nodes.some(n => index.get(n.manifest.id)?.commit !== n.commit)) {
          throw new Error('Repository changed during loading. Refresh to check links.')
        }
        // Use one copy of the active graph. Discard the duplicate response data.
        setResult({ visible, graph: active, snapshot: { ...snapshot, repositories: [
          { alias: current, graph: active }, ...snapshot.repositories.slice(1),
        ] } })
      } catch (reason) {
        if (signal.aborted) return
        // Cancelling a previous request may leave the server finishing a Git read.
        if (reason instanceof ApiClientError && reason.status === 429 && retries) {
          timer = window.setTimeout(() => void read(active, retries - 1), 250 * (4 - retries))
          return
        }
        setResult({ visible, graph: active, error: reason instanceof Error ? reason.message : String(reason) })
      }
    }
    // Coalesce rapid checkbox changes before starting another local Git read.
    timer = window.setTimeout(() => void read(graph), 120)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [graph, visible, current])
  function toggle(alias: string) {
    if (alias === current) return
    setSelection(previous => previous.includes(alias) ? previous.filter(item => item !== alias) : [...previous, alias])
  }
  const ready = result?.visible === visible && result.graph === graph
  const snapshot = useMemo(() => {
    if (!result || result.graph !== graph || visible.length < 2) return
    if (result.visible === visible) return result.snapshot
    // Keep earlier graphs in place during additions. A change to the set can
    // change the resolution of a reference, so wait for fresh link checks.
    const repositories = result.snapshot?.repositories.filter(row => visible.includes(row.alias))
    if (repositories && repositories.length > 1) return { repositories, links: [] }
  }, [result, graph, visible])
  return { aliases, current, visible, toggle, snapshot,
    loading: visible.length > 1 && !ready, error: ready ? result.error : undefined }
}

export type CanvasState = ReturnType<typeof useCanvas>

export function RepositoryPicker({ canvas }: { canvas: CanvasState }) {
  const { aliases, current, visible, toggle } = canvas
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!open) return
    function outside(event: Event) {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('focusin', outside)
    return () => {
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('focusin', outside)
    }
  }, [open])
  return <div className="repo-dropdown" ref={root} onKeyDown={event => {
    if (event.key === 'Escape' && open) {
      event.stopPropagation()
      setOpen(false)
      trigger.current?.focus()
    }
  }}>
    <button ref={trigger} className="repository-picker" aria-expanded={open} aria-controls="repository-options"
      aria-label={'Repositories · ' + current + ' active · ' + visible.length + ' visible'}
      onClick={() => setOpen(previous => !previous)}>
      <span>{current}</span>{visible.length > 1 && <strong>+{visible.length - 1}</strong>}
      <span aria-hidden="true">▾</span>
    </button>
    <div id="repository-options" hidden={!open} className="canvas-picker" role="group" aria-label="Visible repositories">
      <div className="repo-heading">Show on canvas</div>
      {aliases.map(alias => <div key={alias} className="canvas-option">
        <label><input type="checkbox" checked={visible.includes(alias)} disabled={alias === current}
          onChange={() => toggle(alias)} /> {alias}</label>
        {alias === current ? <span>Active</span> :
          <a href={repositoryLink(alias)} aria-label={'Activate ' + alias}
            title="Switch the active repository for search, inspection and agent commands">Activate</a>}
      </div>)}
    </div>
  </div>
}

export function CanvasControls({ canvas, selected, fit }: {
  canvas: CanvasState; selected: string | null; fit: (ids: string[]) => void
}) {
  const { current, visible, snapshot, error, loading } = canvas
  const [limit, setLimit] = useState(30)
  const [all, setAll] = useState(false)
  useEffect(() => { setAll(false); setLimit(30) }, [selected, snapshot])
  const regions = new Map(snapshot?.repositories.map(item => [item.alias, item]))
  const links = snapshot?.links ?? []
  const filtered = !selected || all ? links : links.filter(link =>
    (link.from_alias === current && link.from_id === selected) ||
    (link.status === 'verified' && link.target_alias === current && link.experiment === selected))
  if (visible.length < 2) return null
  return <div className="canvas-tools">
    {snapshot?.repositories.map(region => 'error' in region ?
      <span key={region.alias} className="error">{region.alias} · {region.error.replaceAll('_', ' ')}</span> :
      <button key={region.alias} disabled={!region.graph.nodes.length} onClick={() => fit([regionId(region.alias)])}
        aria-label={'Fit ' + region.alias}>Fit {region.alias} · {region.graph.nodes.length}</button>)}
    {loading && <span role="status">Loading graphs…</span>}
    {error && <span role="alert" className="error">{error}</span>}
    {snapshot && !loading && <details className="canvas-refs">
      <summary>External references · {filtered.length}{filtered.length !== links.length && ' of ' + links.length}</summary>
      <div className="canvas-list">
        <p>Solid arrows show parentage. Dashed arrows point to cited experiments.</p>
        {selected && <button onClick={() => setAll(!all)}>{all ? 'Selected experiment' : 'All references'}</button>}
        {!filtered.length && <p className="muted">No external references in this selection.</p>}
        {filtered.slice(0, limit).map((link, i) => {
          const target = regions.get(link.target_alias ?? '')
          const tip = target && 'graph' in target && graphIndex(target.graph).get(link.experiment)?.commit
          return <Reference key={i} link={link} historical={tip !== link.commit}
            fit={() => fit([keyOf(link.from_alias, link.from_id, current),
              keyOf(link.target_alias!, link.experiment, current)])} />
        })}
        {filtered.length > limit && <button onClick={() => setLimit(limit + 30)}>Show more references</button>}
      </div>
    </details>}
  </div>
}
