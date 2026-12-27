import { Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow } from '@xyflow/react'
import type { Edge as FlowEdge, Node, NodeProps, ReactFlowInstance } from '@xyflow/react'
import { TraversalMenu } from './TraversalMenu'
import type { MenuPosition } from './TraversalMenu'
import { useEffect, useMemo, useRef, useState } from 'react'

import { restoreViewport, route, sessionKey } from './workspace'
import { branchIndex, loadBranches } from './branches'
import { StatusLabel } from './Filters'
import type { Status } from './Filters'
import { layoutGraph } from './layout'
import type { RunIndicator } from './RunDashboard'
import type { Graph } from './types'

export type ExperimentFlowNode = Node<
  { runs?: RunIndicator; status: Status; title: string; expId: string; commit: string; match?: boolean; dimmed?: boolean; hidden?: number; revealed?: boolean; toggle?: () => void },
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

const nodeTypes = { experiment: ExperimentNode }

interface GraphPaneProps {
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

export function GraphPane({ runIndicators, graph, selectedId, included, theme, searchMatches, hasSearch, onSelect, onTraverse }: GraphPaneProps) {
  const [menu, setMenu] = useState<MenuPosition | null>(null)
  const [viewport] = useState(restoreViewport)
  const storageKey = 'explorer:branches:' + (route.alias ? route.alias + ':' : '') + (graph.github_url ?? graph.repository ?? 'local')
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => loadBranches(storageKey))
  const index = useMemo(() => branchIndex(graph), [graph])
  const effective = useMemo(() => index.reveal(collapsed, searchMatches), [index, collapsed, searchMatches])
  const view = useMemo(() => index.project(effective), [index, effective])
  const flow = useRef<ReactFlowInstance<ExperimentFlowNode> | null>(null)
  const [fit, setFit] = useState<string[] | null>(null)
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
  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify([...collapsed].filter(id => index.children.has(id))))
    } catch { /* Keep working in memory when browser storage is blocked. */ }
  }, [storageKey, collapsed, index])

  useEffect(() => {
    if (!fit) return
    const frame = requestAnimationFrame(() => {
      void flow.current?.fitView({
        nodes: fit.length ? fit.map(id => ({ id })) : undefined,
        padding: 0.22, maxZoom: 1.3, duration: 220,
      })
      setFit(null)
    })
    return () => cancelAnimationFrame(frame)
  }, [fit, view])

  function changeBranches(next: ReadonlySet<string>, targets: string[] = []) {
    setCollapsed(next)
    setFit(targets)
  }

  const highlighting = included.size > 1
  // dark arrowheads on a dark canvas would vanish; theme the marker only
  const arrowColor = theme === 'dark' ? '#94a3b8' : '#374151'
  const dotColor = theme === 'dark' ? '#39404e' : '#c9cdd4'
  const nodes = useMemo<ExperimentFlowNode[]>(() => {
    const positioned = layoutGraph(view.graph)
    const byId = new Map(view.graph.nodes.map(node => [node.manifest.id, node]))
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
          title: node?.manifest.title ?? position.id,
          expId: position.id,
          runs: runIndicators?.get(position.id),
          status: node?.manifest.status ?? 'unspecified',
          revealed: collapsed.has(position.id) && !effective.has(position.id),
          hidden: view.counts.get(position.id),
          toggle: index.children.has(position.id) ? () => {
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
  }, [view, index, collapsed, effective, runIndicators, selectedId, included, searchMatches, hasSearch, highlighting])

  const edges = useMemo<FlowEdge[]>(
    () =>
      view.graph.edges.map((edge) => {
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
    [view, arrowColor, hasSearch, searchMatches, included, highlighting, theme],
  )

  return (
    <div className="graph-pane">
      <div className="graph-actions">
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
        <span className="muted">{view.graph.nodes.length} / {graph.nodes.length} visible</span>
        {effective.size !== collapsed.size && <span>Showing matches in collapsed branches</span>}
      </div>
      {menu && <TraversalMenu {...menu} graph={graph} included={included}
        apply={onTraverse} close={() => setMenu(null)} />}
      <div className="graph-canvas">
        <ReactFlow
          onInit={instance => { flow.current = instance }}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          colorMode={theme}
          nodesDraggable={false}
          nodesConnectable={false}
          fitView={!viewport}
          defaultViewport={viewport}
          onMoveEnd={(_, view) => {
            if (!route.alias) return
            try {
              sessionStorage.setItem(sessionKey + ':viewport', JSON.stringify(view))
            } catch { /* Storage is optional. */ }
          }}
          minZoom={0.01}
          maxZoom={2}
          onNodeContextMenu={(event, node) => {
            event.preventDefault()
            setMenu({ anchor: node.id, x: event.clientX, y: event.clientY })
          }}
          onNodeClick={(event, node) => onSelect(node.id, event.metaKey || event.ctrlKey)}
        >
          <Background gap={24} color={dotColor} />
          <Controls showInteractive={false} />
          <MiniMap<ExperimentFlowNode> pannable zoomable ariaLabel="Experiment minimap"
            onClick={(_, point) => {
              const instance = flow.current
              if (instance) void instance.setCenter(point.x, point.y, { zoom: instance.getZoom(), duration: 180 })
            }}
            nodeColor={node => node.selected ? 'var(--accent)' : node.data.match ? '#f5b942' : 'var(--muted)'}
            bgColor="var(--panel)" maskColor="color-mix(in srgb, var(--bg) 65%, transparent)"
            maskStrokeColor="var(--accent)" maskStrokeWidth={2} nodeBorderRadius={8} />
        </ReactFlow>
      </div>
    </div>
  )
}
