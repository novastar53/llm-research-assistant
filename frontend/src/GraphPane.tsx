import { Background, Controls, Handle, MarkerType, Position, ReactFlow } from '@xyflow/react'
import type { Edge as FlowEdge, Node, NodeProps } from '@xyflow/react'
import { TraversalMenu } from './TraversalMenu'
import type { MenuPosition } from './TraversalMenu'
import { useMemo, useState } from 'react'

import { layoutGraph } from './layout'
import type { Graph } from './types'

export type ExperimentFlowNode = Node<
  { title: string; expId: string; commit: string; match?: boolean; dimmed?: boolean },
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
      <div className="exp-node__commit" title={`commit ${data.commit}`}>
        {data.commit.slice(0, 12)}
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  )
}

const nodeTypes = { experiment: ExperimentNode }

interface GraphPaneProps {
  graph: Graph
  selectedId: string | null
  theme: 'dark' | 'light'
  searchMatches: Set<string>
  hasSearch: boolean
  included: ReadonlySet<string>
  onTraverse: (ids: ReadonlySet<string>, focus: string | null) => void
  onSelect: (id: string, toggle: boolean) => void
}

export function GraphPane({ graph, selectedId, included, theme, searchMatches, hasSearch, onSelect, onTraverse }: GraphPaneProps) {
  const [menu, setMenu] = useState<MenuPosition | null>(null)
  const highlighting = included.size > 1
  // dark arrowheads on a dark canvas would vanish; theme the marker only
  const arrowColor = theme === 'dark' ? '#94a3b8' : '#374151'
  const dotColor = theme === 'dark' ? '#39404e' : '#c9cdd4'
  const nodes = useMemo<ExperimentFlowNode[]>(() => {
    const positioned = layoutGraph(graph)
    return positioned.map((position) => {
      const node = graph.nodes.find((n) => n.manifest.id === position.id)
      return {
        id: position.id,
        type: 'experiment' as const,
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
          commit: node?.commit ?? '',
          match: searchMatches.has(position.id),
          dimmed: (hasSearch || highlighting) && !included.has(position.id)
            && !searchMatches.has(position.id),
        },
        selected: included.has(position.id),
        ariaLabel: position.id === selectedId ? position.id + " (inspecting)" : position.id,
      }
    })
  }, [graph, selectedId, included, searchMatches, hasSearch, highlighting])

  const edges = useMemo<FlowEdge[]>(
    () =>
      graph.edges.map((edge) => {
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
    [graph, arrowColor, hasSearch, searchMatches, included, highlighting, theme],
  )

  return (
    <div className="graph-pane">
      <button className="traversal-trigger" aria-haspopup="dialog"
        onClick={event => {
          const rect = event.currentTarget.getBoundingClientRect()
          setMenu({ anchor: selectedId, x: rect.left, y: rect.bottom + 4 })
        }}>
        Select ▾
      </button>
      {menu && <TraversalMenu {...menu} graph={graph} included={included}
        apply={onTraverse} close={() => setMenu(null)} />}
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        colorMode={theme}
        nodesDraggable={false}
        nodesConnectable={false}
        fitView
        minZoom={0.2}
        maxZoom={2}
        onNodeContextMenu={(event, node) => {
          event.preventDefault()
          setMenu({ anchor: node.id, x: event.clientX, y: event.clientY })
        }}
        onNodeClick={(event, node) => onSelect(node.id, event.metaKey || event.ctrlKey)}
      >
        <Background gap={24} color={dotColor} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
