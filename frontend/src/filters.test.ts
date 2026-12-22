import { expect, it } from 'vitest'
import { defaults, matchesFor } from './Filters'
import type { Graph } from './types'

const graph: Graph = {
  nodes: ['base', 'trial', 'leaf', 'other'].map(id => ({
    branch: 'experiments/' + id, commit: id,
    manifest: {
      id, title: id, description: '',
      parents: id === 'trial' ? [{ id: 'base', commit: 'pin', relationship: 'extends' }] : [],
      ...(id === 'base' ? {} : { status: 'completed', tags: [id === 'other' ? 'noise' : 'text'] }),
    },
  })),
  edges: [['base', 'trial'], ['trial', 'leaf']].map(([source, target]) => ({
    source, target, source_commit: 'pin', relationship: 'extends',
  })),
  commit_dates: { trial: '2026-03-21T00:00:00', leaf: '2026-03-22T00:00:00' },
}

it('intersects text search with branch, tag, status and incoming relationship', () => {
  const filters = { ...defaults, branch: 'base', tag: 'text', status: 'completed' }
  expect([...matchesFor(graph, filters, '')]).toEqual(['trial', 'leaf'])
  expect([...matchesFor(graph, { ...filters, relationship: 'extends' }, 'text')]).toEqual(['trial'])
  expect(matchesFor(graph, filters, 'noise').size).toBe(0)
  expect([...matchesFor(graph, { ...defaults, status: 'unspecified' }, '')]).toEqual(['base'])
})

it('includes both local date boundaries and ignores missing timestamps when filtering by date', () => {
  const range = { ...defaults, from: '2026-03-21', to: '2026-03-22' }
  expect([...matchesFor(graph, range, '')]).toEqual(['trial', 'leaf'])
  expect([...matchesFor(graph, { ...range, to: range.from }, '')]).toEqual(['trial'])
})

it('includes the branch root and handles removed branches after refresh', () => {
  expect([...matchesFor(graph, { ...defaults, branch: 'trial' }, '')]).toEqual(['trial', 'leaf'])
  expect(matchesFor(graph, { ...defaults, branch: 'gone' }, '').size).toBe(0)
})
