import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Background, Controls, Handle, Position, ReactFlow, type NodeProps, type ReactFlowInstance } from '@xyflow/react'
import { api } from './api'
import { canvasLayout, keyOf, type Card } from './canvasLayout'
import { experimentLink } from './workspace'
import type { CanvasLink, CanvasSnapshot } from './types'
import './sharedCanvas.css'

function Region({ data }: NodeProps<Card>) {
  return <div className="canvas-region" style={{ borderColor: data.color }}>
    <strong>{data.alias}</strong>
  </div>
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

const nodeTypes = { region: Region, trial: Trial }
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

interface Props {
  aliases: string[]
  current: string
  theme: 'dark' | 'light'
  onClose: () => void
}

function Snapshot({ snapshot, theme }: { snapshot: CanvasSnapshot; theme: Props['theme'] }) {
  const flow = useRef<ReactFlowInstance<Card> | null>(null)
  const { nodes, edges, trials } = useMemo(() => canvasLayout(snapshot), [snapshot])
  const [focus, select] = useState('')
  const [limit, setLimit] = useState(30)
  const selected = trials.get(focus)
  function inspect(key: string) {
    select(key)
    setLimit(30)
  }
  function fit(...ids: string[]) {
    void flow.current?.fitView({ nodes: ids.map(id => ({ id })), padding: 0.2, maxZoom: 1.2 })
  }
  const links = focus ? snapshot.links.filter(link => keyOf(link.from_alias, link.from_id) === focus ||
    (link.status === 'verified' && link.target_alias && keyOf(link.target_alias, link.experiment) === focus)) : snapshot.links
  const cull = trials.size > 250
  return <div className="canvas-view">
    <div className="canvas-map">
      {trials.size ? <ReactFlow<Card> id="shared-canvas" nodes={nodes} edges={edges} nodeTypes={nodeTypes}
        colorMode={theme} minZoom={0.01} maxZoom={2} nodesConnectable={false} nodesDraggable={false}
        onlyRenderVisibleElements={cull} fitView={!cull} onInit={instance => {
          flow.current = instance
          if (cull) void instance.fitView()
        }}
        onNodeClick={(_, node) => inspect(node.type === 'trial' ? node.id : '')}
        onEdgeClick={(_, edge) => inspect(edge.source)} onPaneClick={() => inspect('')}>
        <Background gap={24} />
        <Controls showInteractive={false} />
      </ReactFlow> : <p>No experiments to display.</p>}
    </div>
    <aside>
      <h3>Repositories</h3>
      {snapshot.repositories.map(region => <div className="canvas-row" key={region.alias}>
        <strong>{region.alias}</strong>
        {'error' in region ? <span className="error">{region.error.replaceAll('_', ' ')}</span>
          : <button disabled={!region.graph.nodes.length} onClick={() => fit(region.alias)}>
            Fit · {region.graph.nodes.length}
          </button>}
      </div>)}
      {selected && <section>
        <button onClick={() => inspect('')}>All references</button>
        <h3>{selected.manifest.title}</h3>
        <Revision alias={focus.split(':')[0]} id={selected.manifest.id} commit={selected.commit} />
        <p>{selected.manifest.description}</p>
      </section>}
      <h3>External references · {links.length}</h3>
      {!links.length && <p className="muted">No explicit references {focus ? 'for this experiment' : 'in these manifests'}.</p>}
      {links.slice(0, limit).map((link, i) => {
        const target = keyOf(link.target_alias ?? '', link.experiment)
        return <Reference key={i} link={link} historical={trials.get(target)?.commit !== link.commit}
          fit={() => fit(keyOf(link.from_alias, link.from_id), target)} />
      })}
      {links.length > limit && <button onClick={() => setLimit(limit + 30)}>Show more references</button>}
    </aside>
  </div>
}

export function SharedCanvas({ aliases, current, theme, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const pending = useRef<AbortController | null>(null)
  const [selected, setSelected] = useState([current || aliases[0]])
  const [snapshot, setSnapshot] = useState<CanvasSnapshot>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => {
      pending.current?.abort()
      node.close()
    }
  }, [])
  async function load() {
    const controller = new AbortController()
    pending.current = controller
    setLoading(true)
    setError('')
    setSnapshot(undefined)
    try {
      const result = await api.canvas(selected, controller.signal)
      if (!controller.signal.aborted) setSnapshot(result)
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }
  return <dialog className="shared-canvas" ref={dialog} aria-labelledby="canvas-title"
    onCancel={event => { event.preventDefault(); onClose() }} onKeyDown={event => event.stopPropagation()}>
    <header>
      <h2 id="canvas-title">Shared canvas</h2>
      <span className="canvas-solid">Parent → child</span>
      <span className="canvas-dashed">Experiment → cited revision</span>
      <button onClick={onClose}>Close</button>
    </header>
    <div className="canvas-picker">
      {aliases.map(alias => <label key={alias}>
        <input type="checkbox" checked={selected.includes(alias)} disabled={loading} onChange={event => {
          setSelected(event.target.checked ? [...selected, alias] : selected.filter(item => item !== alias))
          setSnapshot(undefined)
          setError('')
        }} /> {alias}
      </label>)}
      <button disabled={selected.length < 2 || loading} onClick={load}>
        {snapshot ? 'Refresh snapshot' : 'Show graphs'}
      </button>
    </div>
    {snapshot ? <Snapshot snapshot={snapshot} theme={theme} /> : <div className="canvas-empty">
      {error ? <p className="error" role="alert">{error}</p> : loading ? <p role="status">Checking local revisions…</p> :
        <><h3>Choose two or more repositories</h3>
          <p>Show their local graphs together. Only verified references draw dashed arrows.</p></>}
    </div>}
  </dialog>
}
