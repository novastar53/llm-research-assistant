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
    ReactFlow: ({ nodes, onInit, onNodeClick }: {
      nodes: { id: string; selected?: boolean }[]
      onInit: (value: object) => void
      onNodeClick: (event: React.MouseEvent, node: { id: string }) => void
    }) => {
      useLayoutEffect(() => { onInit({ fitView }) }, [onInit])
      return nodes.map(node => <span key={node.id} data-selected={node.selected}
        data-id={node.id} onClick={event => onNodeClick(event, node)}>{node.id}</span>)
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
  vi.spyOn(sessionApi, 'workspaces').mockResolvedValue({})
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
  document.getSelection()?.removeAllRanges()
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
  const picker = await openSessions()
  await act(async () => picker.querySelector<HTMLButtonElement>('[aria-pressed]')!.click())
  await settleFeatures(host)
}

const select = (id: string) => act(async () => host.querySelector<HTMLElement>('[data-id="' + id + '"]')!.click())
const button = (text: string) => [...host.querySelectorAll('button')].find(b => b.textContent === text)!
const click = (text: string) => act(async () => button(text).click())

it('captures two distinct launches without binding either one to later graph clicks', async () => {
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({ revision: 2 })
  const create = vi.spyOn(sessionApi, 'create').mockResolvedValueOnce(session)
    .mockResolvedValueOnce({ ...session, id: 'd'.repeat(32) })
  await select('base')
  await act(async () => { expect(await window.startResearchSession!('Codex', '')).toBe(session.id) })
  await select('other')
  await act(async () => { expect(await window.startResearchSession!('Claude Code', '')).toBe('d'.repeat(32)) })
  await select('base')
  expect(create.mock.calls).toEqual([
    ['Codex', expect.objectContaining({ focus: 'base', experiments: [{ id: 'base', commit: current }] })],
    ['Claude Code', expect.objectContaining({ focus: 'other', experiments: [{ id: 'other', commit: current }] })],
  ])
  expect(update).not.toHaveBeenCalled()
  expect(host.querySelector('.sessions-button')?.textContent).toBe('Sessions')
})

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
  expect(host.querySelector('.sessions-button')?.textContent).toBe('Sessions')
  expect(selected()).toEqual([])
})

it('saves only explicit drafts and keeps edits during a pending save local', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  let finish!: (r: {revision: number}) => void
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({revision: 3})
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await chooseSession()
  expect(button('Update session').disabled).toBe(true)
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Remove pin 1"]')!.click())
  expect(update).not.toHaveBeenCalled()
  await click('Update session')
  await act(async () => host.querySelector<HTMLButtonElement>('.pin-banner button')!.click())
  expect(host.querySelector('.app__side')?.textContent).toContain('experiments/base @ ' + current.slice(0, 12))
  expect(host.querySelector('.pin-banner')).toBeNull()
  expect(host.querySelector('.pin-open')).toBeNull()
  expect(update).toHaveBeenCalledTimes(1)
  expect(update).toHaveBeenCalledWith(session.id, 1, { ...target, pinned_excerpts: [] })
  await openSessions()
  expect(button('Independent exploration').disabled).toBe(true)
  await expect(window.startResearchSession!('Codex', '')).rejects.toThrow()
  await act(async () => finish({revision: 2}))
  expect(update).toHaveBeenCalledTimes(1)
  expect(button('Independent exploration').disabled).toBe(false)
  await dismissSessions()
  await click('Update session')
  expect(button('Update session').disabled).toBe(true)
  expect(update).toHaveBeenLastCalledWith(session.id, 2, expect.objectContaining({
    experiments: [{id: 'base', commit: current}, {id: 'other', commit: current}], pinned_excerpts: [],
  }))
})

it('stops publishing after a stale revision until the user reconnects', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  const update = vi.spyOn(sessionApi, 'update').mockRejectedValue(
    new ApiClientError(409, { code: 'session_conflict', message: 'stale' }))
  await chooseSession()
  expect(button('Update session').disabled).toBe(true)
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Remove pin 1"]')!.click())
  expect(update).not.toHaveBeenCalled()
  await click('Update session')
  expect(host.textContent).toContain('Session changed in another tab')
  await act(async () => host.querySelector<HTMLButtonElement>('.pin-banner button')!.click())
  expect(button('Update session').disabled).toBe(true)
  expect(update).toHaveBeenCalledTimes(1)
  await chooseSession()
  expect(host.textContent).not.toContain('Session changed in another tab')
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

it('restores independent HEAD tracking after a branch advances during a pinned session', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({ revision: 2 })
  const tip = 'c'.repeat(40)
  await select('other')
  await chooseSession()
  await select('other')
  vi.mocked(api.graph).mockResolvedValue({
    ...graph, nodes: graph.nodes.map(node => node.manifest.id === 'other' ? { ...node, commit: tip } : node),
  })
  await click('Refresh')
  const side = () => host.querySelector('.app__side')?.textContent
  expect(side()).toContain('experiments/other @ ' + current.slice(0, 12))
  await openSessions()
  await click('Independent exploration')
  expect(selected()).toEqual(['other'])
  expect(side()).toContain('experiments/other @ ' + tip.slice(0, 12))
  expect(host.querySelector('.pin-banner')).toBeNull()
  expect(update).not.toHaveBeenCalled()
})

it('retains the draft if validation fails, and retries only on request', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({ revision: 2 })
    .mockRejectedValueOnce(new ApiClientError(400, { code: 'invalid', message: 'Missing revision' }))
  vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  await chooseSession()
  vi.mocked(api.share).mockClear()
  await select('other')
  await click('Update session')
  expect(host.textContent).toContain('Missing revision')
  expect(button('Update session').disabled).toBe(false)
  expect(update).toHaveBeenCalledTimes(1)
  expect(api.share).not.toHaveBeenCalled()
  await click('Update session')
  expect(update.mock.calls[1]).toEqual(update.mock.calls[0])
  expect(button('Update session').disabled).toBe(true)
  expect(host.textContent).not.toContain('Missing revision')
})

it('keeps an independent historical pin through a session visit and a failed launch', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: target })
  vi.spyOn(sessionApi, 'create').mockRejectedValue(new Error('unreachable pin'))
  await select('other')
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent?.includes('Commit history'))!.click())
  const commits = host.querySelector<HTMLSelectElement>('[aria-label="Commit"]')!
  await act(async () => {
    commits.value = old
    commits.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await chooseSession()
  await act(async () => { await expect(window.startResearchSession!('Codex', '')).rejects.toThrow('unreachable pin') })
  expect(selected().sort()).toEqual(['base', 'other'])
  expect(button('Update session').disabled).toBe(true)
  await openSessions()
  await click('Independent exploration')
  expect(selected()).toEqual(['other'])
  expect(host.querySelector('.app__side')?.textContent).toContain('experiments/other @ ' + old.slice(0, 12))
  expect(host.querySelector('.pin-banner')).not.toBeNull()
})

it('reconciles the previous selection with the latest graph after a slow launch', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: {
    experiments: [{ id: 'base', commit: old }], focus: 'base',
  } })
  let finish!: (value: typeof session) => void
  const create = vi.spyOn(sessionApi, 'create').mockImplementation(() => new Promise(resolve => { finish = resolve }))
  await select('other')
  await chooseSession()
  let pending!: Promise<string>
  await act(async () => { pending = window.startResearchSession!('Codex', '') })
  vi.mocked(api.graph).mockResolvedValue({ ...graph, nodes: graph.nodes.slice(0, 2) })
  await click('Refresh')
  await act(async () => {
    finish({ ...session, id: 'c'.repeat(32) })
    expect(await pending).toBe('c'.repeat(32))
  })
  expect(create).toHaveBeenCalledWith('Codex', expect.objectContaining({ experiments: [{ id: 'base', commit: old }] }))
  expect(selected()).toEqual([])
  expect(host.querySelector('.sessions-button')?.textContent).toBe('Sessions')
})

it('can explicitly submit a new excerpt inside the full-screen reader', async () => {
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...session, research: { ...target, focus: 'other' } })
  const update = vi.spyOn(sessionApi, 'update').mockResolvedValue({ revision: 2 })
  vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  await chooseSession()
  expect(button('Update session').disabled).toBe(true)
  await act(async () => host.querySelector<HTMLButtonElement>('.pin-open')!.click())
  await settleFeatures(host)
  await click('Fullscreen')
  const text = host.querySelector('.reader-prose p')!.firstChild!
  const range = document.createRange()
  range.setStart(text, 0)
  range.setEnd(text, 2)
  await act(async () => {
    document.getSelection()!.removeAllRanges()
    document.getSelection()!.addRange(range)
    document.dispatchEvent(new Event('pointerup'))
  })
  expect(update).not.toHaveBeenCalled()
  expect(host.querySelector('dialog')?.textContent).toContain('Session draft')
  expect(button('Update session').closest('dialog')).not.toBeNull()
  await click('Update session')
  expect(update).toHaveBeenCalledWith(session.id, 1, { ...target, excerpt: { ...excerpt, end: 2 } })
})


it('refreshes managed agent ownership when the sessions dashboard reopens', async () => {
  const list = vi.spyOn(sessionApi, 'list')
    .mockResolvedValue([{ ...session, ownership: { state: 'attached', agent: 'claude' } }])
  expect(list).not.toHaveBeenCalled()
  expect((await openSessions()).textContent).toContain('Claude attached')
  await dismissSessions()
  list.mockResolvedValue([{ ...session, ownership: { state: 'detached' } }])
  const menu = await openSessions()
  expect(menu.textContent).toContain('Detached')
  expect(menu.textContent).not.toContain('Claude attached')
})

const detachedSession = {
  ...session, updated_at: 'now', ownership: { state: 'detached' as const },
  experiment_count: 2, pin_count: 1,
}

async function openSessions() {
  await act(async () => host.querySelector<HTMLButtonElement>('.sessions-button')!.click())
  await settleFeatures(host)
  return host.querySelector<HTMLDialogElement>('dialog.sessions[open]')!
}

async function dismissSessions() {
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Dismiss sessions"]')!.click())
  expect(host.querySelector('dialog.sessions')).toBeNull()
}

it('opens the detached list or full dashboard from the Mac menu without selecting a session', async () => {
  vi.stubGlobal('explorerNativeAttach', true)
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession, {
    ...session, id: 'b'.repeat(32), name: 'Busy', ownership: { state: 'attached', agent: 'claude' },
  }])
  const read = vi.spyOn(sessionApi, 'read')
  await act(async () => { expect(window.showResearchSessions!(true)).toBe(true) })
  await settleFeatures(host)
  const dialog = host.querySelector<HTMLDialogElement>('dialog.sessions[open]')!
  expect(dialog.querySelectorAll('section')).toHaveLength(1)
  expect(dialog.querySelector('a')?.getAttribute('href')).toBe('/attach-session/' + session.id)
  expect(window.showResearchSessions!(false)).toBe(false)
  await act(async () => { dialog.dispatchEvent(new Event('cancel', { cancelable: true })) })
  await act(async () => { expect(window.showResearchSessions!(false)).toBe(true) })
  await settleFeatures(host)
  expect(host.querySelectorAll('dialog.sessions section')).toHaveLength(2)
  await dismissSessions()
  expect(read).not.toHaveBeenCalled()
})

it.each(['metaKey', 'ctrlKey'] as const)('keeps %s+K inside Sessions while renaming', async modifier => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  const panel = await openSessions()
  await click('Rename')
  const input = panel.querySelector<HTMLInputElement>('[aria-label="Session name"]')!
  const shortcut = () => new KeyboardEvent('keydown', {
    key: 'k', [modifier]: true, bubbles: true, cancelable: true,
  })
  await act(async () => { input.dispatchEvent(shortcut()) })
  expect(host.querySelector('.search-dropdown')).toBeNull()
  await dismissSessions()
  await act(async () => { window.dispatchEvent(shortcut()) })
  expect(host.querySelector('.search-dropdown')).not.toBeNull()
})

it('renames an inspected session without changing research, then confirms closure and restores browsing', async () => {
  await select('base')
  vi.spyOn(sessionApi, 'read').mockResolvedValue({ ...detachedSession, research: target })
  const rename = vi.spyOn(sessionApi, 'rename').mockResolvedValue({
    ...detachedSession, name: 'Check controls', updated_at: 'later',
  })
  const close = vi.spyOn(sessionApi, 'close').mockResolvedValue({ closed: true })
  const update = vi.spyOn(sessionApi, 'update')
  await chooseSession()
  vi.mocked(sessionApi.list).mockResolvedValue([detachedSession])
  const menu = await openSessions()
  expect(menu.textContent).toContain('2 experiments')
  await click('Rename')
  const input = menu.querySelector<HTMLInputElement>('input[aria-label="Session name"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, ' Check controls ')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('Save')
  expect(rename).toHaveBeenCalledWith(detachedSession, 'Check controls')
  expect(host.querySelector('.sessions-button')?.textContent).toContain('Check controls')
  expect(update).not.toHaveBeenCalled()
  await click('Close')
  await click('Cancel')
  expect(close).not.toHaveBeenCalled()
  await click('Close')
  await click('Confirm close')
  expect(close).toHaveBeenCalledWith(expect.objectContaining({ updated_at: 'later' }))
  expect(host.querySelector('.sessions-button')?.textContent).toBe('Sessions')
  expect(selected()).toEqual(['base'])
})

it('only offers native attachment for a detached session and blocks unsafe actions after refresh', async () => {
  vi.stubGlobal('explorerNativeAttach', true)
  const list = vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  const create = vi.spyOn(sessionApi, 'create')
  const menu = await openSessions()
  expect(menu.querySelector('a')?.getAttribute('href')).toBe('/attach-session/' + session.id)
  for (const state of ['attached', 'unknown'] as const) {
    list.mockResolvedValue([{ ...detachedSession, ownership: { state } }])
    await click('Refresh status')
    expect(menu.querySelector('a')).toBeNull()
    expect(button('Attach agent…').disabled).toBe(true)
    expect(button('Close').disabled).toBe(true)
    expect(button('Rename').disabled).toBe(false)
  }
  expect(create).not.toHaveBeenCalled()
})

it('shows a terminal fallback in browsers and preserves a session when a close loses a race', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([{ ...detachedSession, alias: 'lab', revision: 7 }])
  vi.spyOn(sessionApi, 'close').mockRejectedValue(new Error('An agent is attached.'))
  const menu = await openSessions()
  await click('Attach agent…')
  expect(menu.textContent).toContain('scientist session attach ' + session.id + ' --agent codex --expect-revision 7 --workspace auto')
  await act(async () => menu.querySelector<HTMLInputElement>('.session-item input[type=checkbox]')!.click())
  expect(menu.textContent).toContain('absolute path')
  for (const agent of ['codex', 'claude']) {
    expect(menu.textContent).toContain('scientist --repos "/path/to/repos.toml" session attach ' +
      session.id + ' --agent ' + agent + ' --expect-revision 7 --workspace auto')
  }
  await click('Done')
  await click('Close')
  await click('Confirm close')
  expect(menu.querySelector('[role="alert"]')?.textContent).toContain('agent is attached')
  expect(menu.querySelector('strong')?.textContent).toBe(session.name)
})

it('uses the session repository for edits from a different dashboard route', async () => {
  const item = { ...detachedSession, alias: 'other' }
  const post = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'))
  await sessionApi.rename(item, 'Different')
  expect(post).toHaveBeenCalledWith('/api/explorer/sessions/rename?session=' + item.id + '&repo=other',
    expect.objectContaining({ method: 'POST', body: JSON.stringify({ name: 'Different', expected_update: 'now' }) }))
})

const checkout = {
  kind: 'managed' as const, branch: 'experiments/study', commit: current,
  path: '/a local folder/雪', dirty: false, token: 'e'.repeat(64),
}

it('loads workspaces on demand once per alias and copies a full path in the browser', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([
    { ...detachedSession, alias: 'lab' },
    { ...detachedSession, id: '1'.repeat(32), alias: 'lab' },
    { ...detachedSession, id: '2'.repeat(32), alias: 'other' },
  ])
  const workspaces = vi.mocked(sessionApi.workspaces)
  workspaces.mockResolvedValueOnce({ [session.id]: checkout }).mockRejectedValueOnce(new Error())
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
  try {
    expect(workspaces).not.toHaveBeenCalled()
    const menu = await openSessions()
    expect(workspaces.mock.calls.map(([alias]) => alias)).toEqual(['lab', 'other'])
    expect(menu.querySelectorAll('.workspace-warning')).toHaveLength(2)
    expect(menu.querySelector('.workspace-facts')?.textContent).toContain('study')
    expect(menu.querySelector('.workspace-state')?.textContent).toBe('Clean')
    expect(menu.querySelector('.workspace-tools a')).toBeNull()
    await click('Copy path')
    expect(writeText).toHaveBeenCalledWith(checkout.path)
    expect(menu.textContent).toContain('Copied')
    await dismissSessions()
    expect(workspaces.mock.calls.every(([, signal]) => signal.aborted)).toBe(true)
  } finally {
    Reflect.deleteProperty(navigator, 'clipboard')
  }
})

it('offers native actions for verified snapshots and removes them on a warning', async () => {
  vi.stubGlobal('explorerNativeWorkspace', true)
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  const workspaces = vi.mocked(sessionApi.workspaces)
  workspaces.mockResolvedValueOnce({
    [session.id]: { ...checkout, kind: 'snapshot', branch: null, dirty: true },
  }).mockResolvedValueOnce({
    [session.id]: { kind: 'unknown', dirty: null, warning: 'Workspace branch changed.' },
  })
  const menu = await openSessions()
  expect(menu.textContent).toContain('Detached HEAD')
  expect(menu.querySelector('.workspace-state')?.textContent).toBe('Modified')
  expect([...menu.querySelectorAll('.workspace-tools a')].map(link => link.getAttribute('href')))
    .toEqual(['reveal', 'code'].map(action => '/session-workspace/' + action + '/' + session.id + '/' + checkout.token))
  await click('Refresh status')
  expect(menu.textContent).toContain('Workspace branch changed.')
  expect(menu.querySelector('.workspace-tools')).toBeNull()
  expect(menu.textContent).not.toContain(checkout.path)
})

it('keeps controls usable while scanning and ignores results superseded by refresh', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  const workspaces = vi.mocked(sessionApi.workspaces)
  let finish!: (value: Record<string, typeof checkout>) => void
  workspaces.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce({ [session.id]: { ...checkout, kind: 'existing', dirty: true } })
  const menu = await openSessions()
  expect(menu.textContent).toContain('Checking workspace')
  expect(button('Rename').disabled).toBe(false)
  await click('Refresh status')
  expect(workspaces.mock.calls[0][1].aborted).toBe(true)
  await act(async () => finish({ [session.id]: checkout }))
  expect(menu.querySelector('.workspace-kind')?.textContent).toBe('Existing')
  expect(menu.querySelector('.workspace-state')?.textContent).toBe('Modified')
})

const removalPlan = { session: session.id, path: checkout.path, branch: checkout.branch,
  commit: checkout.commit, token: '3'.repeat(64) }

it('requests a cleanup preview only on Close and keeps by default', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  vi.mocked(sessionApi.workspaces).mockResolvedValue({ [session.id]: checkout })
  const preview = vi.spyOn(sessionApi, 'previewClose').mockResolvedValue(removalPlan)
  const close = vi.spyOn(sessionApi, 'close').mockResolvedValue({ closed: true })
  const menu = await openSessions()
  expect(preview).not.toHaveBeenCalled()
  await click('Close')
  expect(preview).toHaveBeenCalledWith(detachedSession, expect.any(AbortSignal))
  expect(menu.textContent).toContain(checkout.path)
  expect(button('Close and remove workspace')).toBeTruthy()
  await click('Cancel')
  expect(close).not.toHaveBeenCalled()
  await click('Close')
  await click('Close and keep workspace')
  expect(close).toHaveBeenCalledWith(detachedSession)
})

it('uses the reviewed cleanup token for close and remove, preserving the session on conflict', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  vi.mocked(sessionApi.workspaces).mockResolvedValue({ [session.id]: { ...checkout, kind: 'snapshot', branch: null } })
  vi.spyOn(sessionApi, 'previewClose').mockResolvedValue({ ...removalPlan, branch: null })
  const close = vi.spyOn(sessionApi, 'close').mockRejectedValue(new Error('Checkout changed'))
  const menu = await openSessions()
  await click('Close')
  await click('Close and remove workspace')
  expect(close).toHaveBeenCalledWith(detachedSession, removalPlan.token)
  expect(menu.querySelector('[role=alert]')?.textContent).toContain('Checkout changed')
  expect(button('Close and keep workspace')).toBeTruthy()
})

it('never offers removal for a blocked or ordinary checkout', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([detachedSession])
  vi.mocked(sessionApi.workspaces).mockResolvedValue({ [session.id]: checkout })
  const preview = vi.spyOn(sessionApi, 'previewClose').mockResolvedValue({
    ...removalPlan, token: undefined, blocked: 'Ignored results',
  })
  const menu = await openSessions()
  await click('Close')
  expect(menu.textContent).toContain('Ignored results')
  expect(menu.textContent).not.toContain('Close and remove workspace')
  await click('Cancel')
  vi.mocked(sessionApi.workspaces).mockResolvedValue({ [session.id]: { ...checkout, kind: 'existing' } })
  await click('Refresh status')
  await click('Close')
  expect(menu.textContent).not.toContain('Close and remove workspace')
  expect(preview).toHaveBeenCalledTimes(1)
})

it('scans unused workspaces on demand without any open sessions and confirms one removal', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([])
  const unused = vi.spyOn(sessionApi, 'unused').mockResolvedValue([removalPlan, {
    ...removalPlan, session: 'b'.repeat(32), path: '/protected', blocked: 'Local changes', token: undefined,
  }])
  const remove = vi.spyOn(sessionApi, 'remove').mockResolvedValue({ removed: true })
  const menu = await openSessions()
  expect(unused).not.toHaveBeenCalled()
  await click('Unused workspaces')
  expect(unused).toHaveBeenCalledTimes(1)
  expect(menu.textContent).toContain('Local changes')
  await click('Remove workspace…')
  await click('Cancel')
  expect(remove).not.toHaveBeenCalled()
  await click('Remove workspace…')
  await click('Confirm removal')
  expect(remove).toHaveBeenCalledWith(removalPlan.session, removalPlan.token)
  expect(menu.textContent).not.toContain(removalPlan.path)
  expect(menu.textContent).toContain('Local changes')
  expect(menu.textContent).not.toContain('Remove workspace…')
})

it('drops stale unused workspace previews after a failed removal', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([])
  vi.spyOn(sessionApi, 'unused').mockResolvedValueOnce([removalPlan]).mockResolvedValue([])
  vi.spyOn(sessionApi, 'remove').mockRejectedValue(new Error('Another session owns this workspace.'))
  const menu = await openSessions()
  await click('Unused workspaces')
  await click('Remove workspace…')
  await click('Confirm removal')
  expect(menu.textContent).toContain('Another session owns this workspace.')
  expect(menu.textContent).not.toContain('Remove workspace…')
  await click('Refresh status')
  expect(menu.textContent).toContain('No unused workspaces.')
})

it('opts into unclaimed cleanup, confirms selected paths and stops on a conflict', async () => {
  vi.spyOn(sessionApi, 'list').mockResolvedValue([])
  const first = { ...removalPlan, session: null, kind: 'unclaimed' as const, path: '/legacy/first', activity: 'unknown' as const }
  const second = { ...first, path: '/legacy/second', token: 'b'.repeat(64) }
  const third = { ...first, path: '/legacy/third', token: 'c'.repeat(64) }
  const blocked = { ...first, path: '/legacy/blocked', token: undefined, blocked: 'Local process active' }
  const unused = vi.spyOn(sessionApi, 'unused').mockResolvedValueOnce([]).mockResolvedValue([first, second, third, blocked])
  const remove = vi.spyOn(sessionApi, 'removeUnclaimed').mockResolvedValueOnce({ removed: true })
    .mockRejectedValueOnce(new Error('Workspace changed.'))
  const menu = await openSessions()
  await click('Unused workspaces')
  const toggle = [...menu.querySelectorAll<HTMLInputElement>('input[type=checkbox]')]
    .find(input => input.parentElement?.textContent?.includes('Include unclaimed worktrees'))!
  await act(async () => toggle.click())
  expect(unused).toHaveBeenLastCalledWith(expect.any(AbortSignal), true)
  expect(menu.textContent).toContain('idle or unregistered Codex/Claude')
  expect(menu.textContent).toContain('Local process active')
  await click('Select all eligible unclaimed')
  await click('Remove selected (3)…')
  expect(remove).not.toHaveBeenCalled()
  await click('Confirm selected removal')
  expect(remove.mock.calls).toEqual([[first.path, first.token], [second.path, second.token]])
  expect(menu.textContent).toContain('Removed 1 before stopping.')
})

it('shows canonical worktree availability independently of saved sessions', async () => {
  const branch = { experiment: 'base', title: 'Base experiment', branch: 'experiments/base', commit: current }
  const load = vi.spyOn(sessionApi, 'branches').mockResolvedValue([
    { ...branch, paths: ['/legacy/base'], state: 'available', activity: 'no_activity_detected' },
    { ...branch, experiment: 'trial', title: 'Trial', paths: [], state: 'not_created' },
    { ...branch, experiment: 'other', title: 'Other', paths: ['/other'], state: 'reserved',
      session: { ...session, ownership: { state: 'detached' } } },
  ])
  await select('base')
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent?.includes('Commit history'))!.click())
  const commits = host.querySelector<HTMLSelectElement>('[aria-label="Commit"]')!
  await act(async () => {
    commits.value = old
    commits.dispatchEvent(new Event('change', { bubbles: true }))
    host.querySelector<HTMLElement>('[data-id="other"]')!.dispatchEvent(new MouseEvent('click', { bubbles: true, ctrlKey: true }))
  })
  expect(selected().sort()).toEqual(['base', 'other'])
  const create = vi.spyOn(sessionApi, 'create').mockResolvedValue(session)
  expect(load).not.toHaveBeenCalled()
  await click('Worktrees')
  await settleFeatures(host)
  expect(load).toHaveBeenCalledTimes(1)
  const panel = host.querySelector('dialog[open]')!
  expect(panel.textContent).toContain('/legacy/base')
  expect(panel.textContent).toContain('Reserved')
  expect(panel.textContent).toContain('Not created')
  const filter = panel.querySelector<HTMLSelectElement>('select[aria-label="Availability"]')!
  await act(async () => { filter.value = 'available'; filter.dispatchEvent(new Event('change', { bubbles: true })) })
  expect(panel.querySelector('section[aria-label="trial"]')).toBeNull()
  await click('Inspect experiment')
  expect(host.querySelector('dialog[open]')).toBeNull()
  expect(selected()).toEqual(['base'])
  await act(async () => { await window.startResearchSession!('Codex', '') })
  expect(create).toHaveBeenCalledWith('Codex', expect.objectContaining({
    experiments: [{ id: 'base', commit: current }], focus: 'base',
  }))
})
