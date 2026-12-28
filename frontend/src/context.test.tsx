// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from './api'
import { ContextBar, researchContext } from './ContextBar'
import { initialState, reducer } from './state'
import type { Graph } from './types'

const old = 'a'.repeat(40)
const head = 'b'.repeat(40)
const parent = 'c'.repeat(40)
const graph: Graph = {
  repository: 'trials', github_url: 'https://github.com/lab/trials',
  nodes: ['one', 'two'].map(id => ({
    branch: 'experiments/' + id, commit: head,
    manifest: { id, title: id, description: '', parents: [] },
  })),
  edges: [],
}
const pinned = reducer({ ...initialState, graph }, { type: 'select_pinned', id: 'one', commit: old })
const both = reducer(pinned, { type: 'toggle', id: 'two' })
afterEach(() => { vi.restoreAllMocks() })

it('preserves independent revisions, prunes missing nodes and clears', () => {
  const focused = reducer(both, { type: 'select', id: 'one' })
  expect(focused.selection.size).toBe(2)
  expect(focused.revision).toEqual({ kind: 'pinned', commit: old })
  expect(reducer(focused, { type: 'toggle', id: 'one' }).selectedId).toBe('two')
  const refreshed = reducer(both, { type: 'graph_loaded', graph: { ...graph, nodes: [graph.nodes[0]] } })
  expect(refreshed.selection).toEqual(pinned.selection)
  expect(reducer(both, { type: 'clear' }).selection.size).toBe(0)
})

it('copies exact evidence links and historical parent pins without model calls', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Unexpected request'))
  vi.spyOn(api, 'file').mockResolvedValue({
    path: 'experiment.json', commit: old,
    content: JSON.stringify({ id: 'one', parents: [{ id: 'base', commit: parent, relationship: 'extends' }] }),
  })
  vi.spyOn(api, 'files').mockImplementation(async (_, commit) => ({
    commit: commit!, files: [{ path: 'experiment.md', size: 1, kind: 'file' }],
  }))
  const text = await researchContext(graph, both.selection, new AbortController().signal)
  expect(text).toContain('extends base')
  expect(text).toContain('/tree/' + parent)
  for (const sha of [old, head]) expect(text).toContain(graph.github_url + '/blob/' + sha + '/experiment.md')
  expect(text).not.toContain('blog.md')
  expect(fetch).not.toHaveBeenCalled()
})

it('works without a remote and rejects mismatched evidence', async () => {
  const files = vi.spyOn(api, 'files').mockResolvedValue({ commit: head, files: [] })
  const state = reducer(initialState, { type: 'select', id: 'two' })
  const copy = () => researchContext({ ...graph, github_url: null }, state.selection, new AbortController().signal)
  expect(await copy()).toContain(head)
  files.mockResolvedValue({ commit: old, files: [] })
  await expect(copy()).rejects.toThrow('Unexpected revision')
})

it('offers the same Markdown for manual copying if clipboard access fails', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const writeText = vi.fn().mockRejectedValue(new Error('denied'))
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  vi.spyOn(api, 'files').mockResolvedValue({ commit: head, files: [] })
  const selection = reducer(initialState, { type: 'select', id: 'one' }).selection
  const container = document.createElement('div')
  const root = createRoot(container)
  try {
    await act(async () => root.render(
      <ContextBar graph={graph} selection={selection} active="one" dispatch={vi.fn()} />,
    ))
    const copy = [...container.querySelectorAll('button')].find(b => b.textContent?.includes('Copy research'))
    await act(async () => copy!.click())
    expect(writeText).toHaveBeenCalledOnce()
    expect(container.querySelector('textarea')?.value).toBe(writeText.mock.calls[0][0])
  } finally {
    act(() => root.unmount())
    vi.unstubAllGlobals()
  }
})
