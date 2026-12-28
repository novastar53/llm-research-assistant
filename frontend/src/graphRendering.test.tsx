// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Edge } from '@xyflow/react'

import { fixture, id, sizes } from '../benchmarks/fixture'
import { GraphPane, type ExperimentFlowNode } from './GraphPane'
import * as layout from './layout'

interface Scene { nodes: ExperimentFlowNode[]; edges: Edge[]; onlyRenderVisibleElements?: boolean }
let scene: Scene
vi.mock('@xyflow/react', async original => ({
  ...await original<typeof import('@xyflow/react')>(),
  ReactFlow: (props: Scene) => { scene = props; return null },
}))

const graph = fixture(100)
const empty = new Set<string>()
const noop = () => {}
const defaults = {
  graph, selectedId: null, included: empty, theme: 'dark', searchMatches: empty, hasSearch: false,
  onSelect: noop, onTraverse: noop,
  papers: { mode: 'experiments', scan: { error: '', rescan: noop, report: undefined },
    open: noop, change: noop, clearFocus: noop },
} as const

let root: ReturnType<typeof createRoot>
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  root = createRoot(document.createElement('div'))
  vi.spyOn(layout, 'layoutGraph')
})
afterEach(() => {
  act(() => root.unmount())
  localStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function render(props: Partial<React.ComponentProps<typeof GraphPane>>) {
  act(() => root.render(<GraphPane {...defaults} {...props} />))
  return scene
}

function changed<T>(a: T[], b: T[]) {
  return b.filter((entry, i) => a[i] !== entry).length
}

it.each(sizes)('keeps unchanged objects when moving a selection across %i experiments', size => {
  const graph = fixture(size)
  const select = (i: number) => render({ graph, selectedId: id(i), included: new Set([id(i)]) })
  const before = select(0)
  const after = select(1)
  expect(after.nodes).toHaveLength(size)
  expect(after.nodes[0].selected).toBe(false)
  expect(after.nodes[1].selected).toBe(true)
  expect(layout.layoutGraph).toHaveBeenCalledTimes(1)
  expect(changed(before.nodes, after.nodes)).toBe(2)
  expect(after.edges).toBe(before.edges)
})

it('refreshes changed metadata and runs without moving the graph', () => {
  const before = render({})
  const updated = fixture(100)
  updated.nodes[4].commit = 'f'.repeat(40)
  updated.nodes[4].manifest.title = 'Revised'
  const run = { running: 2, failed: 1, label: 'Snapshot' }
  const after = render({ graph: updated, runIndicators: new Map([[id(7), run]]) })
  expect(layout.layoutGraph).toHaveBeenCalledTimes(1)
  expect(changed(before.nodes, after.nodes)).toBe(2)
  expect(after.nodes[4].data).toMatchObject({ title: 'Revised', commit: 'f'.repeat(40) })
  expect(after.nodes[7].data.runs).toBe(run)
  expect(after.edges).toBe(before.edges)
  const edges = updated.edges.map((e, i) => i === 1 ? { ...e, source: id(1) } : e)
  // Supply an independent graph snapshot, as on live refresh.
  const revised = render({ graph: { ...updated, edges } })
  expect(layout.layoutGraph).toHaveBeenCalledTimes(2)
  expect(revised.nodes[2].position.x).toBe(2 * layout.H_GAP)
  expect(revised.nodes[7].data.runs).toBeUndefined()
})

it('updates highlights, theme and temporarily revealed branches', () => {
  const before = render({})
  expect(before.onlyRenderVisibleElements).toBe(false)
  act(() => before.nodes[0].data.toggle!(id(0)))
  expect(scene.nodes).toHaveLength(1)
  const search = { hasSearch: true, searchMatches: new Set([id(1)]) }
  const found = render(search)
  expect(found.nodes[0].data.revealed).toBe(true)
  expect(found.nodes[1].data.match).toBe(true)
  expect(found.edges[0].className).toBe('search-edge--match')
  const group = render({ ...search, included: new Set([id(0), id(1)]), theme: 'light' })
  expect(group.edges[0].className).toBe('selection-edge')
  expect(group.edges[0].markerEnd).toMatchObject({ color: '#2563eb' })
  expect(render({}).nodes).toHaveLength(1)
  act(() => scene.nodes[0].data.toggle!(id(0)))
  expect(scene.nodes).toHaveLength(100)
  expect(scene.edges[0].className).toBeUndefined()
})
