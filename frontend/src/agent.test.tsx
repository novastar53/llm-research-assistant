// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { settleFeatures } from './settleFeatures'
import App from './App'
import { api, ApiClientError } from './api'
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
let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
const selected = () => [...host.querySelectorAll('[data-selected=true]')].map(node => node.textContent)
const events = vi.fn()

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('EventSource', events)
  sessionStorage.setItem('explorer:agent-switch', JSON.stringify({ alias: 'lab', id: 'a'.repeat(32) }))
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
  expect(host.textContent).not.toContain('Follow agent')
  expect(events).not.toHaveBeenCalled()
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

const session = { id: 'f'.repeat(32), name: 'Codex', alias: null, repository: 'lab', revision: 1 }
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

it('restores historical research only on manual choice and hands it to an independent agent', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({revision: 2})
  const next = { ...session, name: 'Claude Code', id: '1'.repeat(32) }
  const create = vi.spyOn(sessionApi, 'create').mockResolvedValue(next)
  expect(selected()).toEqual([])
  await chooseSession()
  expect(selected().sort()).toEqual(['base', 'other'])
  expect(host.querySelector('.app__side')?.textContent).toContain('experiments/base @ ' + old.slice(0, 12))
  expect(update).not.toHaveBeenCalled()
  await expect(window.startResearchSession!('Claude Code', 'other')).rejects.toThrow()
  expect(create).not.toHaveBeenCalled()
  await act(async () => { expect(await window.startResearchSession!('Claude Code', '')).toBe(next.id) })
  expect(create).toHaveBeenCalledWith('Claude Code', expect.objectContaining(target))
  expect(events).not.toHaveBeenCalled()
  expect(update).not.toHaveBeenCalled()
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Remove pin 1"]')!.click())
  expect(update).toHaveBeenCalledWith(next.id, 1, expect.objectContaining({ pinned_excerpts: [] }))
  await act(async () => host.querySelector<HTMLButtonElement>('.session-menu button')!.click())
  expect(selected()).toEqual([])
})

it('serializes rapid manual changes and accurately labels a pinned tip', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  let finish!: (r: {revision: number}) => void
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({revision: 3})
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await chooseSession()
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Remove pin 1"]')!.click())
  await act(async () => host.querySelector<HTMLButtonElement>('.pin-banner button')!.click())
  expect(host.querySelector('.app__side')?.textContent).toContain('experiments/base @ ' + current.slice(0, 12))
  expect(host.querySelector('.pin-banner')).toBeNull()
  expect(host.querySelector('.pin-open')).toBeNull()
  expect(update).toHaveBeenCalledTimes(1)
  await act(async () => finish({revision: 2}))
  expect(update).toHaveBeenLastCalledWith(session.id, 2, expect.objectContaining({
    experiments: [{id: 'base', commit: current}, {id: 'other', commit: current}], pinned_excerpts: [],
  }))
})

it('stops publishing after a stale revision until the user reconnects', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  const update = vi.spyOn(sessionApi, 'update').mockRejectedValue(
    new ApiClientError(409, { code: 'session_conflict', message: 'stale' }))
  await chooseSession()
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Remove pin 1"]')!.click())
  expect(host.textContent).toContain('Session changed or closed')
  await act(async () => host.querySelector<HTMLButtonElement>('.pin-banner button')!.click())
  expect(update).toHaveBeenCalledTimes(1)
  await chooseSession()
  expect(host.textContent).not.toContain('Session changed or closed')
  expect(update).toHaveBeenCalledTimes(1)
})

it('creates repository scope for an empty selection and never assumes the current branch', async () => {
  const create = vi.spyOn(sessionApi, 'create').mockResolvedValue(session)
  vi.spyOn(sessionApi, 'update').mockResolvedValue({ revision: 2 })
  await act(async () => { expect(await window.startResearchSession!('Codex', '')).toBe(session.id) })
  expect(create).toHaveBeenCalledWith('Codex', expect.objectContaining({ focus: null, experiments: [] }))
  expect(events).not.toHaveBeenCalled()
})

it('does not republish a narrowed selection when a branch disappears on refresh', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({ revision: 2 })
  await chooseSession()
  update.mockClear()
  vi.mocked(api.graph).mockResolvedValue({ nodes: graph.nodes.slice(1), edges: [] })
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Refresh')!.click())
  expect(host.textContent).toContain('A selected experiment is missing')
  expect(update).not.toHaveBeenCalled()
})
