import { Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow, useStore } from '@xyflow/react'
import type { Edge as FlowEdge, Node, NodeProps, NodeMouseHandler, ReactFlowInstance } from '@xyflow/react'
import { TraversalMenu } from './TraversalMenu'
import type { MenuPosition } from './TraversalMenu'
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { CanvasControls, canvasTypes, fitRepositoryHash, type CanvasState } from './SharedCanvas'
import { canvasLayout, regionId, type Card } from './canvasLayout'
import { experimentLink, restoreViewport, route, sessionKey } from './workspace'
import { branchIndex, loadBranches } from './branches'
import { StatusLabel } from './Filters'
import type { Status } from './Filters'
import { graphIndex } from './graphIndex'
import { layoutGraph } from './layout'
import { matchPapers, paperLayout } from './literatureGraph'
import type { GraphMode } from './literatureGraph'
import { citationEdges, CitationPath, PaperCard, PaperControls } from './PaperGraph'
import type { PaperNode, PaperView } from './PaperGraph'
import type { RunIndicator } from './runIndicators'
import type { Graph } from './types'

export interface GraphNavigation {
  ids: string[]
  fit: boolean
  request: string
}

export type ExperimentFlowNode = Node<
  { shared?: boolean; combined?: boolean; runs?: RunIndicator; status: Status; title: string; expId: string; commit: string; match?: boolean; hidden?: number; revealed?: boolean; toggle?: (id: string) => void },
  'experiment'
>

// Only cross the detail boundary on zoom. Panning does not update card content.
const isOverview = (state: { transform: [number, number, number] }) => state.transform[2] < 0.35

function ExperimentNode({ data, selected }: NodeProps<ExperimentFlowNode>) {
  const compact = useStore(isOverview) && !selected && !data.match
  return (
    <div
      className={`exp-node${selected ? ' exp-node--selected' : ''}${data.match ? ' exp-node--match' : ''}${compact ? ' exp-node--compact' : ''}`}
      style={
        data.match
          ? {
              borderColor: selected ? '#6ea8fe' : '#f5b942',
              backgroundColor: 'rgba(245, 185, 66, 0.16)',
              boxShadow: selected
                ? '0 0 0 3px #6ea8fe, 0 0 0 6px rgba(245, 185, 66, 0.5), 0 0 18px rgba(110, 168, 254, 0.3)'
                : '0 0 0 3px rgba(245, 185, 66, 0.32), 0 0 18px rgba(245, 185, 66, 0.22)',
            }
          : undefined
      }
    >
      <Handle type="target" position={Position.Left} />
      {data.shared && <>
        <Handle type="source" id="cite" position={Position.Bottom} style={{ left: 29 }} />
        <Handle type="target" id="cited-up" position={Position.Bottom} style={{ left: 151 }} />
      </>}
      {data.combined && <Handle type="target" id="paper" position={Position.Top} />}
      {compact ? <div className="exp-node__title" title={data.title}>{data.expId}</div> : <>
        <div className="exp-node__title">{data.title}</div>
        <div className="exp-node__id">{data.expId}</div>
        <StatusLabel status={data.status} />
        {data.runs && <span className="run-indicator" title={data.runs.label} aria-label={data.runs.label} role="img">
          {data.runs.running > 0 && <span>▶ {data.runs.running}</span>}
          {data.runs.failed > 0 && <span className="error">× {data.runs.failed}</span>}
        </span>}
        <div className="exp-node__commit" title={`commit ${data.commit}`}>
          {data.commit.slice(0, 12)}
        </div>
      </>}
      {data.toggle && (
        <button className="branch-toggle nodrag nopan" aria-expanded={data.hidden === undefined || data.revealed}
          disabled={data.revealed}
          aria-label={data.revealed ? 'Revealed by filter: ' + data.expId : data.hidden === undefined ? 'Collapse ' + data.expId
            : `Expand ${data.expId} (${data.hidden} hidden)`}
          title={data.revealed ? 'Temporarily open for matches' : data.hidden === undefined ? 'Collapse descendants' : `Expand branch · ${data.hidden} hidden`}
          onKeyDown={event => event.stopPropagation()}
          onClick={event => { event.stopPropagation(); data.toggle?.(data.expId) }}>
          {data.hidden === undefined ? '−' : `+ ${data.hidden}`}
        </button>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  )
}

type FlowNode = ExperimentFlowNode | PaperNode | Card
const nodeTypes = { ...canvasTypes, experiment: memo(ExperimentNode), paper: memo(PaperCard) }
const edgeTypes = { citation: CitationPath }

// Offscreen nodes cannot be measured by ResizeObserver. Supply the fixed card
// and handle geometry so Fit selected, crossing edges and the minimap still work.
const card = { width: 180, height: 144 }
const handles: ExperimentFlowNode['handles'] = [
  { type: 'target', position: Position.Left, x: -2, y: 69, width: 6, height: 6 },
  { type: 'source', position: Position.Right, x: 176, y: 69, width: 6, height: 6 },
]
const sharedHandles: ExperimentFlowNode['handles'] = [
  ...handles,
  { type: 'source', id: 'cite', position: Position.Bottom, x: 26, y: 141, width: 6, height: 6 },
  { type: 'target', id: 'cited-up', position: Position.Bottom, x: 148, y: 141, width: 6, height: 6 },
]
const cullingThreshold = 250

function sameTopology(a: Graph, b: Graph) {
  return a.nodes.length === b.nodes.length && a.edges.length === b.edges.length &&
    a.nodes.every((n, i) => n.manifest.id === b.nodes[i].manifest.id) &&
    a.edges.every((e, i) => e.source === b.edges[i].source && e.target === b.edges[i].target)
}

// Reuse only the last committed projection. Never mutate a prior render's
// arrays or retain per-selection entries across a browsing session.
function mapShared<T, R>(items: T[], previous: R[] | undefined, project: (item: T, old?: R) => R): R[] {
  const prior = previous ?? []
  let next: R[] | undefined = prior.length === items.length ? undefined : []
  for (let i = 0; i < items.length; i++) {
    const value = project(items[i], prior[i])
    if (!next && value !== prior[i]) next = prior.slice(0, i)
    next?.push(value)
  }
  return next ?? prior
}

function minimapColor(node: FlowNode) {
  if (node.type === 'paper') return 'var(--paper)'
  if ('alias' in node.data) return node.type === 'region' ? 'transparent' : node.data.color
  return node.selected ? 'var(--accent)' : node.data.match ? '#f5b942' : 'var(--muted)'
}

interface GraphPaneProps {
  canvas?: CanvasState
  navigation?: GraphNavigation
  papers: PaperView
  runIndicators?: ReadonlyMap<string, RunIndicator>
  graph: Graph
  selectedId: string | null
  theme: 'dark' | 'light'
  searchMatches: Set<string>
  hasSearch: boolean
  included: ReadonlySet<string>
  onTraverse: (ids: ReadonlySet<string>, focus: string | null) => void
  onSelect: (id: string, toggle: boolean) => void
}

export function GraphPane({ canvas, navigation, papers, runIndicators, graph, selectedId, included, theme, searchMatches, hasSearch, onSelect, onTraverse }: GraphPaneProps) {
  const [menu, setMenu] = useState<MenuPosition | null>(null)
  const [viewport] = useState(restoreViewport)
  const experimentView = useRef(viewport)
  const storageKey = 'explorer:branches:' + (route.alias ? route.alias + ':' : '') + (graph.github_url ?? graph.repository ?? 'local')
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => loadBranches(storageKey))
  const index = useMemo(() => branchIndex(graph), [graph])
  const effective = useMemo(() => index.reveal(collapsed, searchMatches), [index, collapsed, searchMatches])
  const view = useMemo(() => index.project(effective), [index, effective])
  const { mode, focus, scan: { report } } = papers
  const literature = mode === 'literature'
  const combined = mode === 'combined'
  const [page, setPage] = useState(0)
  const matches = useMemo(() => report && mode !== 'experiments'
    ? matchPapers(graph, report) : undefined, [graph, report, mode])
  const visible = literature ? graph : view.graph
  const layout = useMemo(() => mode !== 'experiments'
    ? paperLayout(visible, matches?.sources ?? [], mode, focus, page) : undefined,
  [visible, matches, mode, focus, page])
  const priorLayout = useRef<{ graph: Graph; positions: ReturnType<typeof layoutGraph> }>()
  const positioned = useMemo(() => {
    if (layout) return layout.experiments
    const last = priorLayout.current
    return last && sameTopology(last.graph, visible) ? last.positions : layoutGraph(visible)
  }, [layout, visible])
  useLayoutEffect(() => {
    priorLayout.current = layout ? undefined : { graph: visible, positions: positioned }
  }, [layout, visible, positioned])
  const byId = graphIndex(visible)
  const snapshot = mode === 'experiments' ? canvas?.snapshot : undefined
  const shared = !!snapshot
  const extra = useMemo(() => snapshot && canvasLayout(snapshot, {
    alias: snapshot.repositories[0].alias, visible, positions: positioned,
  }), [snapshot, visible, positioned])
  const cull = mode === 'experiments' && positioned.length + (extra?.nodes.length ?? 0) >= cullingThreshold
  const [flow, setFlow] = useState<{ mode: GraphMode; instance: ReactFlowInstance<FlowNode> } | null>(null)
  const handleInit = useCallback((instance: ReactFlowInstance<FlowNode>) => {
    // The initial viewport may contain no cards at all. In that case a
    // measurement-triggered fit would wait forever for a mounted node.
    if (cull && !experimentView.current) void instance.fitView()
    setFlow({ mode, instance })
  }, [mode, cull])
  const [fit, setFit] = useState<string[] | null>(null)
  useEffect(() => setPage(0), [focus, report])
  useEffect(() => {
    if (mode !== 'experiments' && report) setFit([])
  }, [mode, focus, page, report])
  // Fit when the visible set changes. A refresh must not move a user's viewport
  // or undo a deep link, search or restored session.
  const fitted = useRef<string>()
  const scope = canvas?.visible.join(',')
  useEffect(() => {
    if (!scope || canvas?.loading || canvas?.error || mode !== 'experiments') return
    const initial = !fitted.current
    if (fitted.current === scope) return
    fitted.current = scope
    // A box link crosses a page load. Consume it once the new layout is ready.
    if (initial && !route.experiment && window.location.hash === fitRepositoryHash) {
      history.replaceState(history.state, '', window.location.pathname + window.location.search)
      if (!navigation) setFit(shared ? [regionId(route.alias)] : [])
      return
    }
    if ((!initial || shared) && !searchMatches.size && !(initial && (route.experiment || navigation))) setFit([])
  }, [scope, shared, canvas?.loading, canvas?.error, navigation, mode, searchMatches])
  const followed = useRef(false)
  useEffect(() => {
    if (followed.current || !route.experiment || selectedId !== route.experiment) return
    followed.current = true
    setCollapsed(previous => index.reveal(previous, new Set([selectedId])))
    setFit([selectedId])
  }, [index, selectedId])
  const restoredMatches = useRef(viewport ? searchMatches : null)
  const wasSearching = useRef(Boolean(viewport && searchMatches.size))
  useEffect(() => {
    if (restoredMatches.current === searchMatches) return
    if (searchMatches.size || wasSearching.current) setFit([...searchMatches])
    wasSearching.current = searchMatches.size > 0
  }, [searchMatches])
  const handled = useRef<string>()
  useEffect(() => {
    if (!navigation || handled.current === navigation.request) return
    handled.current = navigation.request
    setMenu(null)
    const targets = new Set(navigation.ids)
    setCollapsed(previous => index.reveal(previous, targets))
    if (navigation.fit) setFit(navigation.ids)
  }, [navigation, index])
  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify([...collapsed].filter(id => index.children.has(id))))
    } catch { /* Keep working in memory when browser storage is blocked. */ }
  }, [storageKey, collapsed, index])

  useEffect(() => {
    // Switching out of a literature view mounts a new ReactFlow instance.
    if (!fit || !flow || flow.mode !== mode) return
    let frame = requestAnimationFrame(() => {
      const transition = {
        duration: 220,
        // A smooth flight between distant cards zooms out to show the
        // entire route, mounting thousands of cards just for the transition.
        interpolate: cull ? 'linear' : 'smooth',
      } as const
      // Region geometry is known even if React Flow has culled the box offscreen.
      const box = fit.length === 1 && extra?.nodes.find(n => n.type === 'region' && n.id === fit[0])
      if (box && box.width && box.height) {
        const bounds = { ...box.position, width: box.width, height: box.height }
        // The loaded toolbar can resize the pane. Let React Flow's ResizeObserver
        // see that change before fitBounds reads its cached viewport dimensions.
        frame = requestAnimationFrame(() => {
          void flow.instance.fitBounds(bounds, { ...transition, padding: 0.1 })
          setFit(null)
        })
        return
      } else {
        void flow.instance.fitView({
          ...transition, nodes: fit.length ? fit.map(id => ({ id })) : undefined,
          padding: 0.22, maxZoom: 1.3,
        })
      }
      setFit(null)
    })
    return () => cancelAnimationFrame(frame)
  }, [fit, view, layout, flow, mode, cull, extra])

  const toggleBranch = useCallback((id: string) => {
    setCollapsed(previous => {
      const next = new Set(previous)
      if (!next.delete(id)) next.add(id)
      return next
    })
    setFit([])
  }, [])
  const nodeClick = useCallback<NodeMouseHandler<FlowNode>>((event, node) => {
    if (node.type === 'region' && node.data.alias === route.alias) {
      setFit([node.id])
    } else if (node.type === 'trial' && node.data.experiment) {
      const { manifest, commit } = node.data.experiment
      window.location.assign(experimentLink(manifest.id, commit, node.data.alias))
    } else if (node.type === 'experiment') onSelect(node.id, event.metaKey || event.ctrlKey)
  }, [onSelect])
  const nodeMenu = useCallback<NodeMouseHandler<FlowNode>>((event, node) => {
    event.preventDefault()
    if (node.type === 'experiment' && !literature) setMenu({ anchor: node.id, x: event.clientX, y: event.clientY })
  }, [literature])

  function changeBranches(next: ReadonlySet<string>, targets: string[] = []) {
    setCollapsed(next)
    setFit(targets)
  }

  const highlighting = included.size > 1
  // dark arrowheads on a dark canvas would vanish; theme the marker only
  const arrowColor = theme === 'dark' ? '#94a3b8' : '#374151'
  const dotColor = theme === 'dark' ? '#39404e' : '#c9cdd4'
  const lastNodes = useRef<ExperimentFlowNode[]>()
  const nodes = useMemo(() => mapShared(positioned, lastNodes.current, ({ id, x, y }, old): ExperimentFlowNode => {
    const node = byId.get(id)!
    const selected = included.has(id)
    const active = selectedId === id
    const match = searchMatches.has(id)
    const status = node.manifest.status ?? 'unspecified'
    const runs = runIndicators?.get(id)
    const hidden = view.counts.get(id)
    const revealed = collapsed.has(id) && !effective.has(id)
    const toggle = !literature && index.children.has(id) ? toggleBranch : undefined
    const ariaLabel = active ? id + ' (inspecting)' : id
    const data = old?.data
    if (old && data && old.id === id && old.position.x === x && old.position.y === y &&
      !!old.handles === (cull || shared) && old.selected === selected && old.ariaLabel === ariaLabel &&
      data.shared === shared && data.combined === combined && data.match === match && data.status === status &&
      data.commit === node.commit && data.title === node.manifest.title && data.runs === runs &&
      data.hidden === hidden && data.revealed === revealed && data.toggle === toggle) return old
    return {
      id, type: 'experiment', ...card, position: { x, y }, selected, ariaLabel,
      ...((shared || cull) && { measured: card, handles: shared ? sharedHandles : handles }),
      className: [active && 'experiment-active', match && 'react-flow-node--search-match'].filter(Boolean).join(' '),
      data: { shared, combined, title: node.manifest.title, expId: id, runs, status, revealed, hidden, toggle,
        commit: node.commit, match },
    }
  }), [positioned, byId, included, selectedId, searchMatches, runIndicators, view, collapsed, effective,
    literature, index, toggleBranch, combined, cull, shared])
  useLayoutEffect(() => { lastNodes.current = nodes }, [nodes])

  const paperNodes = useMemo(() => layout?.papers.map(({ id, paper, count, lane, position }): PaperNode => ({
    id, type: 'paper', position, width: 214, height: 128, selectable: false, focusable: false,
    data: { paper, count, lane, open: papers.open },
  })), [layout, papers.open])
  const displayed = useMemo<FlowNode[]>(() => paperNodes ? [...nodes, ...paperNodes]
    : extra ? [...nodes, ...extra.nodes] : nodes, [nodes, paperNodes, extra])

  const group = highlighting ? included : undefined
  const lastEdges = useRef<FlowEdge[]>()
  const edges = useMemo(() => literature ? [] : mapShared(view.graph.edges, lastEdges.current, (edge, old) => {
    const { source, target } = edge
    const internal = group?.has(source) && group.has(target)
    const match = searchMatches.has(source) || searchMatches.has(target)
    const className = internal ? 'selection-edge' : match ? 'search-edge--match' : undefined
    const color = internal ? (theme === 'dark' ? '#6ea8fe' : '#2563eb') : arrowColor
    if (old && old.source === source && old.target === target && old.className === className &&
      typeof old.markerEnd === 'object' && old.markerEnd.color === color) return old
    return {
      id: source + '->' + target, source, target, className, type: 'smoothstep',
      pathOptions: { borderRadius: 3 },
      markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18, color },
    }
  }), [view, literature, group, searchMatches, theme, arrowColor])
  useLayoutEffect(() => { lastEdges.current = edges }, [edges])

  const citations = useMemo(() => layout && citationEdges(layout.links, combined), [layout, combined])
  const displayedEdges = useMemo(() => citations ? [...edges, ...citations]
    : extra ? [...edges, ...extra.edges] : edges, [edges, citations, extra])

  return (
    <div className="graph-pane">
      {canvas && canvas.aliases.length > 1 && mode === 'experiments' &&
        <CanvasControls canvas={canvas} selected={selectedId} fit={ids => changeBranches(
          index.reveal(collapsed, new Set(ids)), ids)} />}
      <div className="graph-actions">
        <select aria-label="Graph view" className="graph-mode" value={mode}
          onChange={event => papers.change(event.target.value as GraphMode)}>
          <option value="experiments">Experiments</option>
          <option value="literature">Literature</option>
          <option value="combined">Combined</option>
        </select>
        {!literature && <>
          <button className="traversal-trigger" aria-haspopup="dialog"
            onClick={event => {
              const rect = event.currentTarget.getBoundingClientRect()
              setMenu({ anchor: selectedId, x: rect.left, y: rect.bottom + 4 })
            }}>
            Select ▾
          </button>
          <button disabled={!index.children.size}
            onClick={() => changeBranches(new Set(index.children.keys()))}>Collapse all</button>
          <button disabled={!collapsed.size} onClick={() => changeBranches(new Set())}>Expand all</button>
          <button disabled={!included.size}
            onClick={() => changeBranches(index.reveal(collapsed, included), [...included])}>
            Fit selected
          </button>
          {effective.size !== collapsed.size && <span>Showing matches in collapsed branches</span>}
        </>}
        <span className="muted">{shared && canvas?.current + ' · '}{nodes.length} / {graph.nodes.length} visible</span>
      </div>
      {layout && <PaperControls view={papers} matches={matches} layout={layout} setPage={setPage} />}
      {menu && <TraversalMenu {...menu} graph={graph} included={included}
        apply={onTraverse} close={() => setMenu(null)} />}
      <div className="graph-canvas" data-highlight={highlighting || hasSearch || undefined}>
        <ReactFlow<FlowNode> key={mode}
          onlyRenderVisibleElements={cull}
          edgeTypes={edgeTypes}
          onInit={handleInit}
          nodes={displayed}
          edges={displayedEdges}
          nodeTypes={nodeTypes}
          colorMode={theme}
          nodesDraggable={false}
          nodesConnectable={false}
          fitView={!cull && (!!layout || !experimentView.current)}
          defaultViewport={layout ? undefined : experimentView.current}
          onMoveEnd={(_, view) => {
            if (layout) return
            experimentView.current = view
            if (!route.alias) return
            try {
              sessionStorage.setItem(sessionKey + ':viewport', JSON.stringify(view))
            } catch { /* Storage is optional. */ }
          }}
          minZoom={0.01}
          maxZoom={2}
          onNodeContextMenu={nodeMenu}
          onNodeClick={nodeClick}
        >
          <Background gap={24} color={dotColor} />
          <Controls showInteractive={false} />
          <MiniMap<FlowNode> pannable zoomable ariaLabel="Experiment minimap"
            onClick={(_, point) => {
              const instance = flow?.instance
              if (instance) void instance.setCenter(point.x, point.y, {
                zoom: instance.getZoom(), duration: 180, interpolate: cull ? 'linear' : 'smooth',
              })
            }}
            nodeColor={minimapColor}
            bgColor="var(--panel)" maskColor="color-mix(in srgb, var(--bg) 65%, transparent)"
            maskStrokeColor="var(--accent)" maskStrokeWidth={2} nodeBorderRadius={8} />
        </ReactFlow>
      </div>
    </div>
  )
}
