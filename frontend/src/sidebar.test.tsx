// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'

import App from './App'
import { api } from './api'

// Drive the real sidebar through App without requiring React Flow layout in jsdom.
vi.mock('./GraphPane', () => ({
  GraphPane: ({ onSelect }: { onSelect: (id: string) => void }) => (
    <div>{['first', 'second'].map(id =>
      <button key={id} data-select={id} onClick={() => onSelect(id)}>{id}</button>
    )}</div>
  ),
}))

it('retains just one inspector and file panel across selections and advancing HEADs', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  let head = 'a'.repeat(40)
  const old = 'c'.repeat(40)
  const manifest = (id: string) => ({ id, title: id, description: '', parents: [] })
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'graph').mockImplementation(async () => ({
    nodes: ['first', 'second'].map(id => ({
      manifest: manifest(id), branch: 'experiments/' + id, commit: id === 'first' ? head : 'b'.repeat(40),
    })),
    edges: [], monitor_runs: true,
  }))
  vi.spyOn(api, 'commits').mockImplementation(async id =>
    [id === 'first' ? head : 'b'.repeat(40), old].map(commit => ({
      commit, subject: 'Update', committed_at: '2026-12-27T12:00:00Z',
    })))
  vi.spyOn(api, 'files').mockImplementation(async (id, commit) => ({
    commit: commit!, files: [{ path: id + '.md', size: 1, kind: 'file' }],
  }))
  vi.spyOn(api, 'file').mockImplementation(async (id, path, commit) => ({
    path, commit: commit!, content: JSON.stringify(manifest(id)),
  }))
  vi.spyOn(api, 'share').mockResolvedValue({})
  const div = document.createElement('div')
  const root = createRoot(div)
  const check = async (id: string, commit: string) => {
    expect(div.querySelectorAll('.inspector')).toHaveLength(1)
    expect(div.querySelectorAll('.commit-picker')).toHaveLength(1)
    expect(div.querySelectorAll('.runs')).toHaveLength(1)
    expect(div.querySelectorAll('.file-panel')).toHaveLength(1)
    expect(div.querySelector('.inspector h2')?.textContent).toBe(id)
    const toggle = div.querySelector<HTMLButtonElement>('.files-toggle')!
    if (toggle.getAttribute('aria-expanded') === 'false') {
      expect(div.querySelector('.file-tree__file')).toBeNull()
      await act(async () => toggle.click())
    }
    expect(div.querySelector('.file-tree__file')?.textContent).toBe(id + '.md')
    expect(div.querySelector('.file-panel')?.textContent).toContain(commit.slice(0, 12))
  }
  try {
    await act(async () => root.render(<App />))
    for (const id of ['first', 'second', 'first']) {
      await act(async () => div.querySelector<HTMLButtonElement>(`[data-select="${id}"]`)!.click())
      await check(id, id === 'first' ? head : 'b'.repeat(40))
    }
    const refresh = () => act(async () => {
      Array.from(div.querySelectorAll('button')).find(b => b.textContent === 'Refresh')!.click()
    })
    head = 'd'.repeat(40)
    await refresh()
    await check('first', head)
    const choose = (value: string) => act(async () => {
      const select = div.querySelector<HTMLSelectElement>('.commit-picker select')!
      select.value = value
      select.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(api.commits).not.toHaveBeenCalled()
    const history = () => act(async () => div.querySelector<HTMLButtonElement>('.commit-picker button')!.click())
    await history()
    await choose(old)
    head = 'e'.repeat(40)
    await refresh()
    await check('first', old)
    await history()
    await choose('')
    await check('first', head)
  } finally {
    await act(async () => root.unmount())
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
