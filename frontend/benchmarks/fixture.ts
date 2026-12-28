import type { Graph } from '../src/types'

export const sizes = [100, 500, 1000, 5000]
export const id = (i: number) => 'trial-' + String(i).padStart(4, '0')

/** A binary tree with a second, same-depth parent on every eleventh child. */
export function fixture(size: number): Graph {
  const graph: Graph = { repository: 'synthetic-' + size, nodes: [], edges: [] }
  for (let i = 0; i < size; i++) {
    const parent = Math.floor((i - 1) / 2)
    const indexes = i ? [parent] : []
    if (i > 3 && i % 11 === 0) indexes.push(parent % 2 ? parent + 1 : parent - 1)
    const parents = indexes.map(index => ({
      id: id(index), commit: graph.nodes[index].commit,
      relationship: indexes.length === 1 ? 'extends' as const : 'combines' as const,
    }))
    for (const p of parents) {
      graph.edges.push({ source: p.id, target: id(i), source_commit: p.commit, relationship: p.relationship })
    }
    graph.nodes.push({
      branch: 'experiments/' + id(i), commit: (i + 1).toString(16).padStart(40, '0'),
      manifest: { id: id(i), title: 'Learning rate study ' + i, description: '', parents, status: 'completed' },
    })
  }
  return graph
}
