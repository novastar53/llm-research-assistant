import { MarkerType, Position, type Edge, type Node } from '@xyflow/react'
import { layoutGraph, type PositionedNode } from './layout'
import type { CanvasSnapshot, Experiment, Graph } from './types'

export const keyOf = (alias: string, id: string, current?: string) => alias === current ? id : alias + ':' + id
export const regionId = (alias: string) => 'region/' + alias
export type Card = Node<{ alias: string; experiment?: Experiment; color: string }, 'region' | 'trial'>
const palette = ['#5396ed', '#15ac95', '#a287eb', '#db8e35', '#e26580']
const arrow = (color: string) => ({ type: MarkerType.ArrowClosed, color, width: 18, height: 18 })
const handles: Card['handles'] = [
  { type: 'target', position: Position.Left, x: -3, y: 61, width: 6, height: 6 },
  { type: 'source', position: Position.Right, x: 195, y: 61, width: 6, height: 6 },
  { type: 'source', id: 'cite', position: Position.Bottom, x: 26, y: 125, width: 6, height: 6 },
  { type: 'target', id: 'cited', position: Position.Top, x: 26, y: -3, width: 6, height: 6 },
  { type: 'source', id: 'cite-up', position: Position.Top, x: 166, y: -3, width: 6, height: 6 },
  { type: 'target', id: 'cited-up', position: Position.Bottom, x: 166, y: 125, width: 6, height: 6 },
]

// The external graph can contain cycles. It never participates in DAG layout.
export function canvasLayout(snapshot: CanvasSnapshot, active?: {
  alias: string; visible: Graph; positions: PositionedNode[]
}) {
  const nodes: Card[] = []
  const edges: Edge[] = []
  const trials = new Map<string, Experiment>()
  const order = new Map(snapshot.repositories.map((repo, i) => [repo.alias, i]))
  let top = 0
  for (const [i, region] of snapshot.repositories.entries()) {
    if (!('graph' in region) || !region.graph.nodes.length) continue
    const { alias } = region
    const local = active?.alias === alias ? active : undefined
    const graph = local?.visible ?? region.graph
    const color = palette[i % palette.length]
    const positions = local?.positions ?? layoutGraph(graph)
    let width = 0, height = 0
    for (const { x, y } of positions) {
      width = Math.max(width, x + 278)
      height = Math.max(height, y + 248)
    }
    nodes.push({ id: regionId(alias), type: 'region', position: { x: -40, y: top - 64 }, width, height,
      selectable: false, focusable: false, zIndex: -1, data: { alias, color } })
    for (const trial of graph.nodes) trials.set(keyOf(alias, trial.manifest.id, active?.alias), trial)
    const offset = top
    top += height + 100
    // GraphPane already owns the active cards and local edges at the origin.
    if (local) continue
    for (const { id, x, y } of positions) {
      const key = keyOf(alias, id)
      nodes.push({ id: key, type: 'trial', position: { x, y: y + offset },
        ariaLabel: alias + ' / ' + id, width: 198, height: 128, handles,
        data: { alias, color, experiment: trials.get(key) } })
    }
    for (const edge of graph.edges) {
      edges.push({ id: [alias, edge.source, edge.target].join('/'), type: 'smoothstep',
        source: keyOf(alias, edge.source), target: keyOf(alias, edge.target),
        style: { stroke: color, strokeWidth: 2 }, markerEnd: arrow(color) })
    }
  }
  // Draw one connector per pair. The inspector retains every relationship and pin.
  const pairs = new Map<string, Edge>()
  for (const ref of snapshot.links) {
    if (ref.status !== 'verified' || !ref.target_alias) continue
    const source = keyOf(ref.from_alias, ref.from_id, active?.alias)
    const target = keyOf(ref.target_alias, ref.experiment, active?.alias)
    if (!trials.has(source) || !trials.has(target)) continue
    const id = source + '/' + target
    const prior = pairs.get(id)
    if (prior) {
      prior.label = 'Multiple references'
      continue
    }
    const color = '#658de3'
    const upward = order.get(ref.from_alias)! > order.get(ref.target_alias)!
    pairs.set(id, { id, source, target, sourceHandle: upward ? 'cite-up' : 'cite',
      targetHandle: upward ? 'cited-up' : 'cited',
      label: ref.relationship.replaceAll('_', ' '), labelStyle: { fill: 'var(--text)' },
      labelBgStyle: { fill: 'var(--panel)' }, labelBgPadding: [8, 5],
      style: { stroke: color, strokeWidth: 2.5, strokeDasharray: '7 5' }, markerEnd: arrow(color) })
  }
  return { nodes, edges: edges.concat([...pairs.values()]), trials }
}
