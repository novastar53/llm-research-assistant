// @vitest-environment jsdom
import { expect, it } from 'vitest'
import { branchIndex, loadBranches } from './branches'
import type { Graph } from './types'

const graph: Graph = {
  nodes: ['root', 'a', 'b', 'join', 'leaf', 'other'].map(id => ({
    branch: 'experiments/' + id, commit: 'a'.repeat(40),
    manifest: { id, title: id, description: '', parents: [] },
  })),
  edges: [['root', 'a'], ['root', 'b'], ['a', 'join'], ['b', 'join'], ['join', 'leaf']]
    .map(([source, target]) => ({ source, target, source_commit: 'a'.repeat(40), relationship: 'extends' })),
}
const index = branchIndex(graph)
const visible = (ids: ReadonlySet<string>) => index.project(ids).graph.nodes.map(n => n.manifest.id)

it('retains shared descendants and removes only the closed path', () => {
  const closed = new Set(['a'])
  expect(visible(closed)).toContain('leaf')
  expect(index.project(closed).counts.get('a')).toBe(0)
  expect(index.project(closed).graph.edges.filter(e => e.target === 'join').map(e => e.source)).toEqual(['b'])
  expect(index.reveal(closed, new Set(['leaf']))).toEqual(closed)
})

it('counts a shared subtree once per ancestor and preserves independent roots', () => {
  const closed = new Set(index.children.keys())
  expect(visible(closed)).toEqual(['root', 'other'])
  expect(index.project(closed).counts.get('root')).toBe(4)
  closed.delete('root')
  expect(visible(closed)).toEqual(['root', 'a', 'b', 'other'])
  expect(index.project(closed).counts.get('a')).toBe(2)
  expect(visible(new Set())).toHaveLength(6)
})

it('reveals selected or searched nodes without mutating stored branch state', () => {
  const closed = new Set(index.children.keys())
  const temporary = index.reveal(closed, new Set(['leaf', 'b']))
  expect(visible(temporary)).toContain('leaf')
  expect(temporary).toEqual(new Set(['b']))
  expect(visible(closed)).toEqual(['root', 'other'])
})

it('reads saved IDs and tolerates invalid settings', () => {
  localStorage.setItem('one', '["a","b"]')
  localStorage.setItem('two', 'invalid')
  expect(loadBranches('one')).toEqual(new Set(['a', 'b']))
  expect(loadBranches('two').size).toBe(0)
  expect(loadBranches('missing').size).toBe(0)
})
