import type { Graph } from './types'

export function branchIndex(graph: Graph) {
  const children = new Map<string, string[]>()
  const roots = new Set(graph.nodes.map(node => node.manifest.id))
  for (const { source, target } of graph.edges) {
    roots.delete(target)
    const list = children.get(source) ?? []
    list.push(target)
    children.set(source, list)
  }

  function reachable(collapsed: ReadonlySet<string>) {
    const visible = new Set(roots)
    for (const id of visible) {
      if (collapsed.has(id)) continue
      for (const child of children.get(id) ?? []) visible.add(child)
    }
    return visible
  }

  // Start at every visible node so a shared child that is already reachable
  // never forces a different branch open. Keep just one route per target.
  function reveal(collapsed: ReadonlySet<string>, targets: ReadonlySet<string>) {
    if (!targets.size || !collapsed.size) return collapsed
    const seen = reachable(collapsed)
    const via = new Map<string, string>()
    for (const id of seen) {
      for (const child of children.get(id) ?? []) {
        if (seen.has(child)) continue
        via.set(child, id)
        seen.add(child)
      }
    }
    const next = new Set(collapsed)
    for (const target of targets) {
      let parent = via.get(target)
      while (parent !== undefined) {
        next.delete(parent)
        parent = via.get(parent)
      }
    }
    return next.size === collapsed.size ? collapsed : next
  }

  function project(collapsed: ReadonlySet<string>): { graph: Graph; counts: Map<string, number> } {
    const counts = new Map<string, number>()
    if (!collapsed.size) return { graph, counts }
    const visible = reachable(collapsed)
    for (const id of collapsed) {
      if (!visible.has(id) || !children.has(id)) continue
      const hidden = new Set<string>()
      function addChildren(parent: string) {
        for (const child of children.get(parent) ?? []) {
          if (!visible.has(child)) hidden.add(child)
        }
      }
      addChildren(id)
      for (const child of hidden) addChildren(child)
      counts.set(id, hidden.size)
    }
    return {
      counts,
      graph: {
        ...graph,
        nodes: graph.nodes.filter(node => visible.has(node.manifest.id)),
        edges: graph.edges.filter(edge => visible.has(edge.source) && !collapsed.has(edge.source)),
      },
    }
  }

  return { children, reveal, project }
}

export function loadBranches(key: string): Set<string> {
  try {
    const ids: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    if (Array.isArray(ids) && ids.every(id => typeof id === 'string')) return new Set(ids)
  } catch { /* Storage may be unavailable. */ }
  return new Set()
}
