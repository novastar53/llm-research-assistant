// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'

import { TraversalMenu } from './TraversalMenu'
import { initialState, reducer } from './state'
import { traversalOptions } from './traversal'
import type { Graph } from './types'

const ids = ['root', 'left', 'right', 'merge', 'leaf', 'other']
const graph: Graph = {
  nodes: ids.map(id => ({
    branch: 'experiments/' + id, commit: 'a'.repeat(40),
    manifest: { id, title: id, description: '', parents: [] },
  })),
  edges: [
    ['root', 'left'], ['root', 'right'], ['left', 'merge'],
    ['right', 'merge'], ['right', 'leaf'],
  ].map(([source, target]) => ({
    source, target, source_commit: 'b'.repeat(40), relationship: 'extends',
  })),
}

const local = (id: string) => traversalOptions(graph, id, new Set()).local!

it('walks each direction and deduplicates shared ancestors and descendants', () => {
  expect(local('merge').parents).toEqual(new Set(['merge', 'left', 'right']))
  expect(local('merge').ancestors).toEqual(new Set(['merge', 'left', 'right', 'root']))
  expect(local('root').children).toEqual(new Set(['root', 'left', 'right']))
  expect(local('root').descendants).toEqual(new Set(ids.slice(0, 5)))
  expect(local('root').frontier).toEqual(new Set(['root', 'merge', 'leaf']))
  expect(local('merge').siblings).toEqual(new Set(['merge', 'leaf']))
  expect(local('other').siblings).toEqual(new Set(['other']))
})

it('offers graph-wide actions with no active node', () => {
  const { local, global } = traversalOptions(graph, null, new Set(['root', 'left']))
  expect(local).toBeNull()
  expect(global.all).toEqual(new Set(ids))
  expect(global.invert).toEqual(new Set(ids.slice(2)))
  expect(global.clear.size).toBe(0)
})

it('retains pins on overlapping selections and removes stale focus on invert', () => {
  const pinned = reducer({ ...initialState, graph }, {
    type: 'select_pinned', id: 'left', commit: 'c'.repeat(40),
  })
  const state = reducer(pinned, { type: 'traverse', ids: local('merge').ancestors, focus: 'merge' })
  expect(state.selection.get('left')).toEqual(pinned.revision)
  expect(state.selection.get('root')).toEqual({ kind: 'head' })
  expect(state.selectedId).toBe('merge')
  const { invert } = traversalOptions(graph, null, new Set(state.selection.keys())).global
  const next = reducer(state, { type: 'traverse', ids: invert, focus: null })
  expect(next.selectedId).toBeNull()
  expect([...next.selection.keys()]).toEqual(['leaf', 'other'])
})

it('selects the anchor and reachable leaves through the menu', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  // jsdom does not implement the native dialog lifecycle.
  const create = document.createElement.bind(document)
  const spy = vi.spyOn(document, 'createElement').mockImplementation(tag => {
    const element = create(tag)
    if (tag === 'dialog') Object.assign(element, { showModal: vi.fn(), close: vi.fn() })
    return element
  })
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const apply = vi.fn()
  const close = vi.fn()
  try {
    await act(async () => root.render(
      <TraversalMenu anchor="root" graph={graph} x={20} y={20}
        included={new Set()} apply={apply} close={close} />,
    ))
    const buttons = [...host.querySelectorAll('button')]
    expect(buttons.find(b => b.textContent?.startsWith('Select parents'))?.disabled).toBe(true)
    buttons.find(b => b.textContent?.startsWith('Select frontier'))!.click()
    expect(apply).toHaveBeenCalledWith(local('root').frontier, 'root')
    expect(close).toHaveBeenCalledOnce()
  } finally {
    act(() => root.unmount())
    host.remove()
    spy.mockRestore()
    vi.unstubAllGlobals()
  }
})
