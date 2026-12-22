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
  vi.useFakeTimers()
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
  await tick()
  expect(heads).toHaveBeenCalledTimes(1)
  hidden.mockReturnValue(false)
  heads.mockResolvedValue({ one: old })
  await tick()
  expect(refresh).toHaveBeenCalledTimes(1)
  await act(async () => div.querySelector('button')!.click())
  await tick()
  expect(heads).toHaveBeenCalledTimes(2)
  await act(async () => root.unmount())
})
