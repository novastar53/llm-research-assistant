import type { Experiment, Graph } from './types'

// Graph responses are immutable snapshots. Share one index while a snapshot
// is reachable, without retaining past revisions or collapsed projections.
const indexes = new WeakMap<Graph, ReadonlyMap<string, Experiment>>()

export function graphIndex(graph: Graph) {
  let index = indexes.get(graph)
  if (!index) {
    index = new Map(graph.nodes.map(node => [node.manifest.id, node]))
    indexes.set(graph, index)
  }
  return index
}
