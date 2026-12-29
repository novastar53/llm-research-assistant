// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { settleFeatures } from './settleFeatures'
import App from './App'
import { api } from './api'
import { sessionApi } from './sessions'
import type { Graph } from './types'

const fitView = vi.hoisted(() => vi.fn())
vi.mock('@xyflow/react', async importOriginal => {
  const original = await importOriginal<typeof import('@xyflow/react')>()
  const { useLayoutEffect } = await import('react')
  return {
    ...original,
    ReactFlow: ({ nodes, onInit }: {
      nodes: { id: string; selected?: boolean }[]
      onInit: (value: object) => void
    }) => {
      useLayoutEffect(() => { onInit({ fitView }) }, [onInit])
      return nodes.map(node => <span key={node.id} data-selected={node.selected}>{node.id}</span>)
    },
  }
})

const current = 'a'.repeat(40)
const old = 'b'.repeat(40)
const manifest = (id: string) => ({ id, title: id, description: '', parents: [] })
const graph: Graph = {
  nodes: ['base', 'trial', 'other'].map(id => ({
    branch: 'experiments/' + id, commit: current, manifest: manifest(id),
  })),
  edges: [{ source: 'base', target: 'trial', source_commit: old, relationship: 'extends' }],
}
let stream: Stream
let count = 0
class Stream {
  onmessage?: (event: { data: string }) => Promise<void>
  onerror?: () => void
  onopen?: () => void
  close = vi.fn()
  constructor(public url: string) { stream = this }
  send(command: object) {
    return this.onmessage!({ data: JSON.stringify({ request_id: String(++count), ...command }) })
  }
}
let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
const toggle = () => host.querySelector<HTMLInputElement>('[title^="Let a local"] input')!
const selected = () => [...host.querySelectorAll('[data-selected=true]')].map(node => node.textContent)
const ack = vi.fn()
async function send(command: object) {
  await act(async () => { await stream.send(command) })
  await settleFeatures(host)
}

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('EventSource', Stream)
  vi.stubGlobal('fetch', ack.mockResolvedValue({ ok: true }))
  vi.stubGlobal('requestAnimationFrame', (fn: () => void) => window.setTimeout(fn, 0))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id))
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'graph').mockResolvedValue(graph)
  vi.spyOn(api, 'heads').mockResolvedValue({ base: current, trial: current, other: current })
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'commits').mockResolvedValue([current, old].map(commit => ({
    commit, subject: 'test', committed_at: '2026-01-01T00:00:00Z',
  })))
  vi.spyOn(api, 'files').mockImplementation(async (_, commit) => ({
    commit: commit!, files: [{ kind: 'file', size: 8, path: 'blog.md' }],
  }))
  vi.spyOn(api, 'file').mockImplementation(async (id, path, commit) => ({
    commit: commit!, path, content: path === 'blog.md' ? 'one\ntwo\n' : JSON.stringify(manifest(id)),
  }))
  localStorage.setItem('explorer:branches:local', JSON.stringify(['base']))
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
  await act(async () => root.render(<StrictMode><App /></StrictMode>))
  expect(toggle().checked).toBe(false)
  await act(async () => toggle().click())
  expect(stream.url).toBe('/api/explorer/events')
  await act(async () => stream.onopen!())
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
})

it('keeps Follow agent in the header without a built-in chat control', () => {
  const header = host.querySelector('.app__header')!
  expect(header.textContent).toContain('Follow agent')
  expect(header.textContent).not.toContain('Copilot')
  expect(header.contains(toggle())).toBe(true)
})

it('reveals hidden branches, fits and traverses with the original pins, then clears', async () => {
  expect(host.querySelector('.graph-canvas')?.textContent).not.toContain('trial')
  await send({ action: 'show', id: 'trial', commit: old })
  expect(api.commits).not.toHaveBeenCalled()
  expect(api.files).not.toHaveBeenCalled()
  expect(selected()).toEqual(['trial'])
  expect(api.share).toHaveBeenLastCalledWith([{ id: 'trial', commit: old }])
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  expect(fitView).toHaveBeenLastCalledWith(expect.objectContaining({ nodes: [{ id: 'trial' }] }))
  await send({ action: 'highlight', ids: ['trial'], direction: 'ancestors', fit: true })
  expect(selected().sort()).toEqual(['base', 'trial'])
  expect(api.share).toHaveBeenLastCalledWith([{ id: 'trial', commit: old }, { id: 'base', commit: current }])
  await send({ action: 'fit', ids: ['other'] })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  expect(fitView).toHaveBeenLastCalledWith(expect.objectContaining({ nodes: [{ id: 'other' }] }))
  expect(selected().sort()).toEqual(['base', 'trial'])
  await send({ action: 'clear' })
  expect(selected()).toEqual([])
  expect(api.share).toHaveBeenLastCalledWith([])
  expect(ack).toHaveBeenLastCalledWith('/api/explorer/ack', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ request_id: String(count), ok: true }),
  }))
})

it('opens the requested historical source line, returns to graph and stops inside the reader', async () => {
  const open = { action: 'open', id: 'trial', commit: old, path: 'blog.md', line: 2 }
  let visibleAtAck = false
  ack.mockImplementationOnce(async () => {
    visibleAtAck = !!host.querySelector('dialog.reader[open]')
    return { ok: true }
  })
  await send(open)
  expect(visibleAtAck).toBe(true)
  expect(host.querySelector('dialog.reader mark')?.textContent?.trim()).toBe('two')
  expect(host.querySelector('.reader-crumbs code')?.getAttribute('title')).toBe(old)
  await send({ action: 'graph' })
  expect(host.querySelector('dialog.reader')).toBeNull()
  expect(selected()).toEqual(['trial'])
  await send(open)
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Stop following')!.click())
  expect(stream.close).toHaveBeenCalledOnce()
  expect(toggle().checked).toBe(false)
  await send({ action: 'clear' })
  expect(host.querySelector('dialog.reader')).toBeTruthy()
})

it('rejects missing targets and ignores requests still loading after opt-out', async () => {
  await send({ action: 'show', id: 'base', commit: current })
  await send({ action: 'open', id: 'trial', commit: current, path: 'missing' })
  expect(selected()).toEqual(['base'])
  expect(JSON.parse(ack.mock.calls.at(-1)![1].body).ok).toBe(false)
  let resolve!: (heads: Record<string, string>) => void
  vi.mocked(api.heads).mockReturnValueOnce(new Promise(done => { resolve = done }))
  let pending: Promise<void>
  act(() => { pending = stream.send({ action: 'show', id: 'trial', commit: old }) })
  await act(async () => toggle().click())
  await act(async () => { resolve({}); await pending })
  expect(selected()).toEqual(['base'])
  expect(ack).toHaveBeenCalledTimes(2)
})

it('fails closed on connection loss', async () => {
  await act(async () => stream.onerror!())
  expect(toggle().checked).toBe(false)
  expect(host.textContent).toContain('Agent disconnected')
  await send({ action: 'show', id: 'base', commit: old })
  expect(selected()).toEqual([])
  expect(ack).not.toHaveBeenCalled()
})

it('preserves pins across experiments, including agent navigation while the tab is unfocused', async () => {
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  const pins = []
  for (const [id, commit] of [['trial', old], ['base', current]]) {
    await send({ action: 'open', id, commit, path: 'blog.md', line: 2 })
    const text = host.querySelector('mark')!.firstChild!
    await act(async () => {
      const range = document.createRange()
      range.selectNodeContents(text)
      document.getSelection()!.removeAllRanges()
      document.getSelection()!.addRange(range)
      document.dispatchEvent(new Event('pointerup'))
    })
    await act(async () => host.querySelector<HTMLButtonElement>('.pin-evidence')!.click())
    pins.push({ id, commit, path: 'blog.md', start: 4, end: 7 })
  }
  expect(host.querySelectorAll('.comparison li')).toHaveLength(2)
  focus.mockReturnValue(false)
  await send({ action: 'show', id: 'other', commit: current })
  expect(api.share).toHaveBeenLastCalledWith([{ id: 'other', commit: current }], undefined, pins)
  await send({ action: 'clear' })
  expect(api.share).toHaveBeenLastCalledWith([], undefined, pins)
  expect(host.querySelectorAll('.comparison li')).toHaveLength(2)
})

it('checks tips without rebuilding an unchanged graph even when live updates are off', async () => {
  await act(async () => host.querySelector<HTMLInputElement>('[title^="Check local"] input')!.click())
  vi.mocked(api.graph).mockClear()
  await send({ action: 'show', id: 'trial', commit: old })
  await send({ action: 'highlight', ids: ['trial'], direction: 'ancestors', fit: true })
  await send({ action: 'fit', ids: [] })
  await send({ action: 'open', id: 'trial', commit: old, path: 'blog.md', line: 2 })
  expect(host.querySelector('.reader-crumbs code')?.getAttribute('title')).toBe(old)
  await send({ action: 'graph' })
  await send({ action: 'clear' })
  expect(api.heads).toHaveBeenCalledTimes(4)
  expect(api.graph).not.toHaveBeenCalled()
  expect(ack).toHaveBeenCalledTimes(6)
})

it('refreshes after advances, additions and deletions and rejects a vanished target', async () => {
  const revised = graph.nodes.map(node => node.manifest.id === 'other' ? { ...node, commit: old } : node)
  const fresh = { branch: 'experiments/new', commit: current, manifest: manifest('new') }
  vi.mocked(api.graph).mockClear()
    .mockResolvedValueOnce({ ...graph, nodes: revised })
    .mockResolvedValueOnce({ ...graph, nodes: [...revised, fresh] })
    .mockResolvedValueOnce({ ...graph, nodes: revised })
  const heads = { base: current, trial: current, other: old }
  vi.mocked(api.heads).mockResolvedValue(heads)
  await send({ action: 'highlight', ids: ['other'] })
  expect(api.share).toHaveBeenLastCalledWith([{ id: 'other', commit: old }])
  await send({ action: 'show', id: 'other', commit: current })
  expect(api.graph).toHaveBeenCalledTimes(1)
  expect(api.share).toHaveBeenLastCalledWith([{ id: 'other', commit: current }])
  vi.mocked(api.heads).mockResolvedValueOnce({ ...heads, new: current })
  await send({ action: 'show', id: 'new', commit: current })
  expect(selected()).toEqual(['new'])
  await send({ action: 'highlight', ids: ['new'] })
  expect(api.graph).toHaveBeenCalledTimes(3)
  expect(JSON.parse(ack.mock.calls.at(-1)![1].body).ok).toBe(false)
})

it('requires a successful reload after a failed tip check or stale graph', async () => {
  const refresh = [...host.querySelectorAll('button')].find(b => b.textContent === 'Refresh')!
  vi.mocked(api.graph).mockClear().mockRejectedValueOnce(new Error('offline'))
  await act(async () => refresh.click())
  expect(host.querySelector('.badge--stale')).toBeTruthy()
  await send({ action: 'show', id: 'base', commit: current })
  expect(api.heads).not.toHaveBeenCalled()
  expect(host.querySelector('.badge--stale')).toBeNull()
  vi.mocked(api.heads).mockRejectedValue(new Error('heads unavailable'))
  await send({ action: 'show', id: 'other', commit: current })
  expect(selected()).toEqual(['other'])
  vi.mocked(api.graph).mockRejectedValueOnce(new Error('offline'))
  await send({ action: 'show', id: 'base', commit: current })
  expect(api.graph).toHaveBeenCalledTimes(4)
  expect(selected()).toEqual(['other'])
  expect(JSON.parse(ack.mock.calls.at(-1)![1].body).ok).toBe(false)
})

it('does not apply a late full graph response after opt-out', async () => {
  vi.mocked(api.heads).mockResolvedValueOnce({})
  let resolve!: (graph: Graph) => void
  vi.mocked(api.graph).mockReturnValueOnce(new Promise(done => { resolve = done }))
  let pending: Promise<void>
  await act(async () => { pending = stream.send({ action: 'show', id: 'trial', commit: old }) })
  await act(async () => toggle().click())
  await act(async () => { resolve(graph); await pending })
  expect(selected()).toEqual([])
  expect(ack).not.toHaveBeenCalled()
})

it('rejects an agent open without changing selection if the reader module is unavailable', async () => {
  await send({ action: 'show', id: 'base', commit: current })
  vi.doMock('./Reader', () => { throw new Error('Reader download failed') })
  try {
    await send({ action: 'open', id: 'trial', commit: old, path: 'blog.md' })
    expect(JSON.parse(ack.mock.calls.at(-1)![1].body).ok).toBe(false)
    expect(selected()).toEqual(['base'])
    expect(host.querySelector('dialog.reader')).toBeNull()
  } finally {
    vi.doUnmock('./Reader')
  }
})

const session = { id: 'f'.repeat(32), name: 'Codex', alias: null, repository: 'lab', following: false }
const excerpt = { id: 'base', commit: old, path: 'blog.md', start: 0, end: 3 }
const target = {
  experiments: [{ id: 'base', commit: old }, { id: 'other', commit: current }],
  focus: 'base', excerpt, pinned_excerpts: [excerpt],
}

async function chooseSession() {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([session])
  const picker = host.querySelector<HTMLDetailsElement>('.agent-sessions')!
  await act(async () => {
    picker.open = true
    picker.dispatchEvent(new Event('toggle'))
  })
  await act(async () => picker.querySelector<HTMLButtonElement>('[aria-pressed]')!.click())
  await settleFeatures(host)
}

it('separates a named agent tour from a multi-selection and restores the historical commit', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target, view: { initiated_by: 'user' } })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({})
  const reset = vi.spyOn(sessionApi, 'reset').mockResolvedValue({})
  const shared = stream
  await chooseSession()
  expect(shared.close).toHaveBeenCalled()
  expect(toggle().checked).toBe(false)
  expect(selected().sort()).toEqual(['base', 'other'])
  await act(async () => toggle().click())
  expect(stream.url).toBe('/api/explorer/events?session=' + session.id)
  await act(async () => stream.onopen!())
  update.mockClear()
  await send({ action: 'show', id: 'trial', commit: current })
  await send({ action: 'open', id: 'trial', commit: old, path: 'blog.md', line: 2 })
  expect(ack.mock.calls.at(-1)![0]).toBe('/api/explorer/ack?session=' + session.id)
  expect(selected()).toEqual(['trial'])
  expect(update).not.toHaveBeenCalled()
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Return to selection')!.click())
  expect(reset).toHaveBeenCalledWith(session.id)
  expect(selected().sort()).toEqual(['base', 'other'])
  expect(update).toHaveBeenLastCalledWith(session.id, expect.objectContaining(target))
  expect(host.querySelector('dialog.reader')).toBeNull()
})

it('captures research for Open in Agent even while viewing a background agent target', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({
    ...session, research: target,
    view: { initiated_by: 'agent', request_id: 'abc', action: 'show', id: 'trial', commit: current },
  })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({})
  const next = { ...session, name: 'Claude Code', id: '1'.repeat(32) }
  const create = vi.spyOn(sessionApi, 'create').mockResolvedValue(next)
  await chooseSession()
  expect(selected()).toEqual(['trial'])
  expect(update).not.toHaveBeenCalled()
  await expect(window.startResearchSession!('Claude Code', 'other')).rejects.toThrow()
  expect(create).not.toHaveBeenCalled()
  await act(async () => { expect(await window.startResearchSession!('Claude Code', '')).toBe(next.id) })
  expect(create).toHaveBeenCalledWith('Claude Code', expect.objectContaining(target))
  expect(selected().sort()).toEqual(['base', 'other'])
  expect(toggle().checked).toBe(false)
  await act(async () => host.querySelector<HTMLButtonElement>('.session-menu button')!.click())
  expect(selected()).toEqual([])
})

it('creates repository scope for an empty selection and never assumes the current branch', async () => {
  const create = vi.spyOn(sessionApi, 'create').mockResolvedValue(session)
  vi.spyOn(sessionApi, 'update').mockResolvedValue({})
  await act(async () => { expect(await window.startResearchSession!('Codex', '')).toBe(session.id) })
  expect(create).toHaveBeenCalledWith('Codex', expect.objectContaining({ focus: null, experiments: [] }))
  expect(toggle().checked).toBe(false)
})

it('does not republish a narrowed selection when a branch disappears on refresh', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target, view: { initiated_by: 'user' } })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({})
  await chooseSession()
  update.mockClear()
  vi.mocked(api.graph).mockResolvedValue({ nodes: graph.nodes.slice(1), edges: [] })
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Refresh')!.click())
  expect(host.textContent).toContain('A selected experiment is missing')
  expect(update).not.toHaveBeenCalled()
})
