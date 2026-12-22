import type { Graph } from './types'

export const operations = {
  parents: 'Select parents',
  children: 'Select children',
  ancestors: 'Select ancestors',
  descendants: 'Select descendants',
  siblings: 'Select siblings',
  frontier: 'Select frontier',
  all: 'Select entire graph',
  invert: 'Invert selection',
  clear: 'Clear selection',
}

export type Operation = keyof typeof operations

/** Scientific edges come from the graph's current manifests, independent of Git ancestry. */
export function traversalOptions(graph: Graph, anchor: string | null, current: ReadonlySet<string>) {
  const ids = graph.nodes.map(n => n.manifest.id)
  const up = new Map(ids.map(id => [id, new Set<string>()]))
  const down = new Map(ids.map(id => [id, new Set<string>()]))
  for (const { source, target } of graph.edges) {
    up.get(target)?.add(source)
    down.get(source)?.add(target)
  }

  function walk(start: string, edges: Map<string, Set<string>>) {
    // Iterating a Set visits newly appended entries once, including at joins.
    const seen = new Set([start])
    for (const id of seen) {
      for (const next of edges.get(id) ?? []) seen.add(next)
    }
    return seen
  }

  const global = {
    all: new Set(ids),
    invert: new Set(ids.filter(id => !current.has(id))),
    clear: new Set<string>(),
  }
  if (!anchor || !up.has(anchor)) return { global, local: null }
  const parents = up.get(anchor)!
  const siblings = new Set([anchor])
  for (const parent of parents) {
    for (const child of down.get(parent) ?? []) siblings.add(child)
  }
  const descendants = walk(anchor, down)
  return {
    global,
    local: {
      parents: new Set([anchor, ...parents]),
      children: new Set([anchor, ...down.get(anchor)!]),
      ancestors: walk(anchor, up),
      descendants,
      siblings,
      frontier: new Set([anchor, ...[...descendants].filter(id => down.get(id)?.size === 0)]),
    },
  }
}
