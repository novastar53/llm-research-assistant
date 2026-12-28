import { Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow } from '@xyflow/react'
import type { Edge as FlowEdge, Node, NodeProps, ReactFlowInstance } from '@xyflow/react'
import { TraversalMenu } from './TraversalMenu'
import type { MenuPosition } from './TraversalMenu'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type { GraphNavigation } from './agent'
import { restoreViewport, route, sessionKey } from './workspace'
import { branchIndex, loadBranches } from './branches'
import { StatusLabel } from './Filters'
import type { Status } from './Filters'
import { layoutGraph } from './layout'
import { matchPapers, paperLayout } from './literatureGraph'
import type { GraphMode } from './literatureGraph'
import { citationEdges, CitationPath, PaperCard, PaperControls } from './PaperGraph'
import type { PaperNode, PaperView } from './PaperGraph'
import type { RunIndicator } from './runIndicators'
import type { Graph } from './types'

export type ExperimentFlowNode = Node<
  { combined?: boolean; runs?: RunIndicator; status: Status; title: string; expId: string; commit: string; match?: boolean; dimmed?: boolean; hidden?: number; revealed?: boolean; toggle?: () => void },
  'experiment'
>

function ExperimentNode({ data, selected }: NodeProps<ExperimentFlowNode>) {
  return (
    <div
      className={`exp-node${selected ? ' exp-node--selected' : ''}${data.match ? ' exp-node--match' : ''}${data.dimmed ? ' exp-node--dimmed' : ''}`}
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
      {data.combined && <Handle type="target" id="paper" position={Position.Top} />}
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
      {data.toggle && (
        <button className="branch-toggle nodrag nopan" aria-expanded={data.hidden === undefined || data.revealed}
          disabled={data.revealed}
          aria-label={data.revealed ? 'Revealed by filter: ' + data.expId : data.hidden === undefined ? 'Collapse ' + data.expId
            : `Expand ${data.expId} (${data.hidden} hidden)`}
          title={data.revealed ? 'Temporarily open for matches' : data.hidden === undefined ? 'Collapse descendants' : `Expand branch · ${data.hidden} hidden`}
          onKeyDown={event => event.stopPropagation()}
          onClick={event => { event.stopPropagation(); data.toggle?.() }}>
          {data.hidden === undefined ? '−' : `+ ${data.hidden}`}
        </button>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  )
}

type FlowNode = ExperimentFlowNode | PaperNode
const nodeTypes = { experiment: ExperimentNode, paper: PaperCard }
const edgeTypes = { citation: CitationPath }

interface GraphPaneProps {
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

export function GraphPane({ navigation, papers, runIndicators, graph, selectedId, included, theme, searchMatches, hasSearch, onSelect, onTraverse }: GraphPaneProps) {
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
  const [flow, setFlow] = useState<{ mode: GraphMode; instance: ReactFlowInstance<FlowNode> } | null>(null)
  const handleInit = useCallback((instance: ReactFlowInstance<FlowNode>) => {
    setFlow({ mode, instance })
  }, [mode])
  const [fit, setFit] = useState<string[] | null>(null)
  useEffect(() => setPage(0), [focus, report])
  useEffect(() => {
    if (mode !== 'experiments' && report) setFit([])
  }, [mode, focus, page, report])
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
    const frame = requestAnimationFrame(() => {
      void flow.instance.fitView({
        nodes: fit.length ? fit.map(id => ({ id })) : undefined,
        padding: 0.22, maxZoom: 1.3, duration: 220,
      })
      setFit(null)
    })
    return () => cancelAnimationFrame(frame)
  }, [fit, view, layout, flow, mode])

  function changeBranches(next: ReadonlySet<string>, targets: string[] = []) {
    setCollapsed(next)
    setFit(targets)
  }

  const highlighting = included.size > 1
  // dark arrowheads on a dark canvas would vanish; theme the marker only
  const arrowColor = theme === 'dark' ? '#94a3b8' : '#374151'
  const dotColor = theme === 'dark' ? '#39404e' : '#c9cdd4'
  const nodes = useMemo<ExperimentFlowNode[]>(() => {
    const positioned = layout?.experiments ?? layoutGraph(view.graph)
    const byId = new Map(visible.nodes.map(node => [node.manifest.id, node]))
    return positioned.map((position) => {
      const node = byId.get(position.id)
      return {
        id: position.id,
        type: 'experiment' as const,
        // Match the fixed .exp-node card size so MiniMap has dimensions before measurement.
        width: 180,
        height: 144,
        position: { x: position.x, y: position.y },
        className: [
          position.id === selectedId && 'experiment-active',
          searchMatches.has(position.id) && 'react-flow-node--search-match',
        ].filter(Boolean).join(' '),
        style: searchMatches.has(position.id)
          ? { zIndex: 10 }
          : undefined,
        data: {
          combined,
          title: node?.manifest.title ?? position.id,
          expId: position.id,
          runs: runIndicators?.get(position.id),
          status: node?.manifest.status ?? 'unspecified',
          revealed: collapsed.has(position.id) && !effective.has(position.id),
          hidden: view.counts.get(position.id),
          toggle: !literature && index.children.has(position.id) ? () => {
            const next = new Set(collapsed)
            if (!next.delete(position.id)) next.add(position.id)
            changeBranches(next)
          } : undefined,
          commit: node?.commit ?? '',
          match: searchMatches.has(position.id),
          dimmed: (hasSearch || highlighting) && !included.has(position.id)
            && !searchMatches.has(position.id),
        },
        selected: included.has(position.id),
        ariaLabel: position.id === selectedId ? position.id + " (inspecting)" : position.id,
      }
    })
  }, [view, visible, layout, literature, combined, index, collapsed, effective, runIndicators, selectedId, included, searchMatches, hasSearch, highlighting])

  const displayed = useMemo<FlowNode[]>(() => layout ? [
    ...nodes,
    ...layout.papers.map(({ id, paper, count, lane, position }): PaperNode => ({
      id, type: 'paper', position, width: 214, height: 128, selectable: false, focusable: false,
      data: { paper, count, lane, open: papers.open },
    })),
  ] : nodes, [nodes, layout, papers.open])

  const edges = useMemo<FlowEdge[]>(
    () =>
      literature ? [] : view.graph.edges.map((edge) => {
        const internal = included.has(edge.source) && included.has(edge.target)
        const match = searchMatches.has(edge.source) || searchMatches.has(edge.target)
        return {
          id: `${edge.source}->${edge.target}`,
          source: edge.source,
          target: edge.target,
          className: internal ? 'selection-edge' : match ? 'search-edge--match'
            : (highlighting || hasSearch) ? 'search-edge--dimmed' : undefined,
          type: 'smoothstep' as const,
          pathOptions: { borderRadius: 3 },
          markerEnd: {
            type: MarkerType.ArrowClosed, width: 18, height: 18,
            color: internal ? (theme === 'dark' ? '#6ea8fe' : '#2563eb') : arrowColor,
          },
        }
      }),
    [view, literature, arrowColor, hasSearch, searchMatches, included, highlighting, theme],
  )

  const displayedEdges = useMemo(() => layout
    ? [...edges, ...citationEdges(layout.links, combined)] : edges, [layout, edges, combined])

  return (
    <div className="graph-pane">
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
        <span className="muted">{nodes.length} / {graph.nodes.length} visible</span>
      </div>
      {layout && <PaperControls view={papers} matches={matches} layout={layout} setPage={setPage} />}
      {menu && <TraversalMenu {...menu} graph={graph} included={included}
        apply={onTraverse} close={() => setMenu(null)} />}
      <div className="graph-canvas">
        <ReactFlow<FlowNode> key={mode}
          edgeTypes={edgeTypes}
          onInit={handleInit}
          nodes={displayed}
          edges={displayedEdges}
          nodeTypes={nodeTypes}
          colorMode={theme}
          nodesDraggable={false}
          nodesConnectable={false}
          fitView={!!layout || !experimentView.current}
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
          onNodeContextMenu={(event, node) => {
            event.preventDefault()
            if (node.type === 'paper' || literature) return
            setMenu({ anchor: node.id, x: event.clientX, y: event.clientY })
          }}
          onNodeClick={(event, node) => {
            if (node.type !== 'paper') onSelect(node.id, event.metaKey || event.ctrlKey)
          }}
        >
          <Background gap={24} color={dotColor} />
          <Controls showInteractive={false} />
          <MiniMap<FlowNode> pannable zoomable ariaLabel="Experiment minimap"
            onClick={(_, point) => {
              const instance = flow?.instance
              if (instance) void instance.setCenter(point.x, point.y, { zoom: instance.getZoom(), duration: 180 })
            }}
            nodeColor={node => node.type === 'paper' ? 'var(--paper)' : node.selected ? 'var(--accent)' : node.data.match ? '#f5b942' : 'var(--muted)'}
            bgColor="var(--panel)" maskColor="color-mix(in srgb, var(--bg) 65%, transparent)"
            maskStrokeColor="var(--accent)" maskStrokeWidth={2} nodeBorderRadius={8} />
        </ReactFlow>
      </div>
    </div>
  )
}
