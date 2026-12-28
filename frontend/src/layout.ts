import type { Graph } from './types'

export interface PositionedNode {
  id: string
  depth: number
  x: number
  y: number
}

export const H_GAP = 250
export const V_GAP = 260

export function layoutGraph(graph: Graph): PositionedNode[] {
  const ids = graph.nodes.map((node) => node.manifest.id).sort()
  const remaining = new Map<string, number>()
  const primary = new Map<string, string>()
  const outgoing = new Map<string, string[]>()
  for (const { source, target } of graph.edges) {
    remaining.set(target, (remaining.get(target) ?? 0) + 1)
    const parent = primary.get(target)
    if (parent === undefined || source < parent) primary.set(target, source)
    const list = outgoing.get(source) ?? []
    list.push(target)
    outgoing.set(source, list)
  }

  // A merge's depth follows its deepest parent. Its row belongs to the
  // lexicographically first parent, with siblings and roots in ID order.
  const children = new Map<string, string[]>()
  const roots: string[] = []
  for (const id of ids) {
    const parent = primary.get(id)
    if (parent === undefined) roots.push(id)
    else {
      const list = children.get(parent) ?? []
      list.push(id)
      children.set(parent, list)
    }
  }

  // Both passes use explicit work lists so long chains cannot exhaust the JS stack.
  const depths = new Map<string, number>()
  const queue = [...roots]
  for (const id of queue) {
    const depth = depths.get(id) ?? 0
    for (const child of outgoing.get(id) ?? []) {
      depths.set(child, Math.max(depth + 1, depths.get(child) ?? 0))
      const count = remaining.get(child)! - 1
      remaining.set(child, count)
      if (!count) queue.push(child)
    }
  }
  if (queue.length !== ids.length) throw new Error('Expected an acyclic experiment graph.')

  // Visiting right to left, then reversing, gives left-to-right postorder.
  const order: string[] = []
  const stack = [...roots]
  while (stack.length) {
    const id = stack.pop()!
    order.push(id)
    for (const child of children.get(id) ?? []) stack.push(child)
  }
  const rows = new Map<string, number>()
  let nextLeaf = 0
  for (const id of order.reverse()) {
    const group = children.get(id)
    rows.set(id, group
      ? (rows.get(group[0])! + rows.get(group[group.length - 1])!) / 2
      : nextLeaf++ * V_GAP)
  }
  return ids.map(id => {
    const depth = depths.get(id) ?? 0
    return { id, depth, x: depth * H_GAP, y: rows.get(id)! }
  })
}
