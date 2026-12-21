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
