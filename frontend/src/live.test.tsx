// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from './api'
import { changed, snapshot, useLive } from './live'
import { initialState, reducer } from './state'
import type { Graph } from './types'

const head = 'a'.repeat(40)
const old = 'b'.repeat(40)
const graph: Graph = {
  nodes: ['one', 'two'].map(id => ({
    branch: 'experiments/' + id, commit: head,
    manifest: { id, title: id, description: '', parents: [] },
  })),
  edges: [],
}
const pinned = reducer({ ...initialState, graph }, { type: 'select_pinned', id: 'one', commit: old })
const both = reducer(pinned, { type: 'toggle', id: 'two' })

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); vi.unstubAllGlobals() })

it('detects changed, added and removed tips and preserves historical selections', () => {
  expect(changed(graph, { one: head, two: head })).toBe(false)
  expect(changed(graph, { one: head, two: old })).toBe(true)
  expect(changed(graph, { one: head })).toBe(true)
  expect(changed(graph, { one: head, two: head, three: head })).toBe(true)
  expect(snapshot(both)).toEqual([{ id: 'one', commit: old }, { id: 'two', commit: head }])
})

it('polls visible tabs, publishes only on focus and stops polling when disabled', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(false)
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  const share = vi.spyOn(api, 'share').mockResolvedValue({})
  const heads = vi.spyOn(api, 'heads').mockResolvedValue({ one: head, two: head })
  const refresh = vi.fn()
  function Test() {
    const { setLive } = useLive(both, refresh, false)
    return <button onClick={() => setLive(false)}>Stop</button>
  }
  const div = document.createElement('div')
  const root = createRoot(div)
  await act(async () => root.render(<Test />))
  expect(share).not.toHaveBeenCalled()
  focus.mockReturnValue(true)
  await act(async () => { window.dispatchEvent(new Event('focus')) })
  expect(share).toHaveBeenCalledWith(snapshot(both))
  const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  await tick()
  expect(refresh).not.toHaveBeenCalled()
  hidden.mockReturnValue(true)
  document.dispatchEvent(new Event('visibilitychange'))
  await tick()
  expect(heads).toHaveBeenCalledTimes(1)
  hidden.mockReturnValue(false)
  heads.mockResolvedValue({ one: old })
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(refresh).toHaveBeenCalledTimes(1)
  await act(async () => div.querySelector('button')!.click())
  await tick()
  expect(heads).toHaveBeenCalledTimes(2)
  await act(async () => root.unmount())
})

async function mountPoller(state = both) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
  vi.spyOn(document, 'hasFocus').mockReturnValue(false)
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  const heads = vi.spyOn(api, 'heads').mockResolvedValue({ one: head, two: head })
  const refresh = vi.fn()
  function Test({ busy = false, request = '' }) {
    useLive(state, refresh, busy, undefined, undefined, request)
    return null
  }
  const root = createRoot(document.createElement('div'))
  const render = (busy = false, request = '') => act(async () => root.render(<Test busy={busy} request={request} />))
  await render()
  const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
  return { hidden, heads, refresh, render, tick, close: () => act(() => root.unmount()) }
}

it('bounds idle Git checks over ten minutes', async () => {
  const { heads, tick, close } = await mountPoller()
  await tick(600000)
  expect(heads).toHaveBeenCalledTimes(12)
  close()
})

it('backs off after quiet checks and resets on input, changed tips and session changes', async () => {
  const { heads, tick, refresh, render, close } = await mountPoller()
  for (const [i, interval] of [5000, 10000, 30000, 60000].entries()) {
    await tick(interval - 1)
    expect(heads).toHaveBeenCalledTimes(i)
    await tick(1)
    expect(heads).toHaveBeenCalledTimes(i + 1)
  }
  await tick(6000)
  heads.mockResolvedValueOnce({ one: old })
  await act(async () => {
    for (let i = 0; i < 30; i++) window.dispatchEvent(new Event('wheel'))
  })
  expect(heads).toHaveBeenCalledTimes(5)
  expect(refresh).toHaveBeenCalledTimes(1)
  await tick(5000)
  expect(heads).toHaveBeenCalledTimes(6)
  await render(false, 'session-switch')
  await tick(5000)
  expect(heads).toHaveBeenCalledTimes(7)
  close()
  await tick(60000)
  expect(heads).toHaveBeenCalledTimes(7)
})

it('does not overlap checks, cancels hidden work and ignores an obsolete result', async () => {
  const { heads, tick, refresh, hidden, render, close } = await mountPoller()
  let resolve!: (heads: Record<string, string>) => void
  heads.mockImplementationOnce(() => new Promise(done => { resolve = done }))
  await tick(5000)
  window.dispatchEvent(new Event('keydown'))
  await tick(60000)
  expect(heads).toHaveBeenCalledTimes(1)
  hidden.mockReturnValue(true)
  document.dispatchEvent(new Event('visibilitychange'))
  expect(heads.mock.calls[0][0]?.aborted).toBe(true)
  await tick(60000)
  expect(heads).toHaveBeenCalledTimes(1)
  hidden.mockReturnValue(false)
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(heads).toHaveBeenCalledTimes(2)
  await act(async () => resolve({ one: old }))
  expect(refresh).not.toHaveBeenCalled()
  await render(true)
  await tick(60000)
  expect(heads).toHaveBeenCalledTimes(2)
  await render(false)
  await tick(5000)
  expect(heads).toHaveBeenCalledTimes(3)
  close()
})

it('shares the lookup for a graph while resolving new HEADs and retaining pins', () => {
  const nodes = [...graph.nodes]
  const build = vi.spyOn(nodes, 'map')
  const state = { ...both, graph: { ...graph, nodes } }
  snapshot(state)
  snapshot({ ...state, selection: new Map(state.selection) })
  expect(build).toHaveBeenCalledTimes(1)
  const updated = { ...graph, nodes: nodes.map(node => ({ ...node, commit: 'c'.repeat(40) })) }
  expect(snapshot({ ...state, graph: updated }).map(s => s.commit)).toEqual([old, 'c'.repeat(40)])
  expect(snapshot({ ...state, graph: null })).toEqual([])
})

it('preserves the delay across failed full reloads and wakes on input', async () => {
  const { heads, refresh, render, tick, close } = await mountPoller({ ...both, stale: true })
  await tick(5000)
  expect(refresh).toHaveBeenCalledTimes(1)
  await render(true)
  await render(false)
  await tick(9999)
  expect(refresh).toHaveBeenCalledTimes(1)
  await tick(1)
  expect(refresh).toHaveBeenCalledTimes(2)
  await tick(6000)
  window.dispatchEvent(new Event('pointerdown'))
  expect(refresh).toHaveBeenCalledTimes(3)
  expect(heads).not.toHaveBeenCalled()
  close()
})
