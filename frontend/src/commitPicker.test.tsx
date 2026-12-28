// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'

import { api } from './api'
import { Inspector } from './Inspector'

it('lists dated commits and switches between a pinned snapshot and HEAD', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const head = 'a'.repeat(40)
  const old = 'b'.repeat(40)
  const manifest = { id: 'trial', title: 'Current', description: '', parents: [] }
  const node = { branch: 'experiments/trial', commit: head, manifest }
  const committed_at = '2026-01-15T12:00:00+00:00'
  vi.spyOn(api, 'commits').mockResolvedValue([
    { commit: head, committed_at, subject: 'Update results' },
    { commit: old, committed_at, subject: 'Initial trial' },
  ])
  vi.spyOn(api, 'file').mockResolvedValue({
    commit: old, path: 'experiment.json',
    content: JSON.stringify({ ...manifest, title: 'Previous' }),
  })
  const props = {
    graph: { nodes: [node], edges: [] }, node, onSelectParent: vi.fn(),
    onReturnToHead: vi.fn(), onClose: vi.fn(), onSelectExperiment: vi.fn(),
  }
  const container = document.createElement('div')
  const root = createRoot(container)
  try {
    await act(async () => root.render(<Inspector {...props} revision={{ kind: 'head' }} />))
    expect(api.commits).not.toHaveBeenCalled()
    await act(async () => container.querySelector<HTMLButtonElement>('.commit-picker button')!.click())
    expect(api.commits).toHaveBeenCalledTimes(1)
    const select = container.querySelector('select')!
    expect(select.options[0].text).toContain('HEAD')
    expect(select.options[1].text).toContain(new Date(committed_at).toLocaleString())
    expect(select.options[1].text).toContain('Initial trial')
    select.value = old
    select.dispatchEvent(new Event('change', { bubbles: true }))
    expect(props.onSelectParent).toHaveBeenCalledWith('trial', old)
    await act(async () => root.render(
      <Inspector {...props} revision={{ kind: 'pinned', commit: old }} />,
    ))
    expect(container.querySelector('h2')?.textContent).toBe('Previous')
    expect(select.value).toBe(old)
    select.value = ''
    select.dispatchEvent(new Event('change', { bubbles: true }))
    expect(props.onReturnToHead).toHaveBeenCalledOnce()
  } finally {
    act(() => root.unmount())
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})

it('cancels closed history, blocks stale tips and retries on the next expansion', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const head = 'a'.repeat(40)
  const entry = { commit: head, subject: 'Current tip', committed_at: '2026-12-27T00:00:00Z' }
  const manifest = { id: 'trial', title: 'Trial', description: '', parents: [] }
  const node = { branch: 'experiments/trial', commit: head, manifest }
  const commits = vi.spyOn(api, 'commits')
    .mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValueOnce([{ ...entry, commit: 'b'.repeat(40) }])
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce([entry])
  const container = document.createElement('div')
  const root = createRoot(container)
  const toggle = () => act(async () => container.querySelector<HTMLButtonElement>('.commit-picker button')!.click())
  try {
    await act(async () => root.render(<Inspector graph={{ nodes: [node], edges: [] }} node={node}
      revision={{ kind: 'head' }} onSelectParent={vi.fn()} onSelectExperiment={vi.fn()}
      onClose={vi.fn()} onReturnToHead={vi.fn()} />))
    await toggle()
    expect(container.textContent).toContain('Loading history')
    await toggle()
    expect(commits.mock.calls[0][1]?.aborted).toBe(true)
    await toggle()
    expect(container.textContent).toContain('Refresh graph')
    expect(container.querySelector('select')).toBeNull()
    await toggle()
    await toggle()
    expect(container.textContent).toContain('History unavailable')
    await toggle()
    await toggle()
    expect(container.querySelector('option')?.textContent).toContain('Current tip')
  } finally {
    act(() => root.unmount())
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
