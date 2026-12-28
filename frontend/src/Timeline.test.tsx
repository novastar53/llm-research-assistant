// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import App from './App'
import { api } from './api'
import type { TimelinePage } from './types'

vi.mock('./GraphPane', () => ({
  GraphPane: ({ onSelect }: { onSelect: (id: string, toggle: boolean) => void }) =>
    <button onClick={() => onSelect('base', false)}>Select base</button>,
}))

const pin = 'a'.repeat(40)
const head = 'b'.repeat(40)
const manifest = (id: string) => ({ id, title: id, parents: [], description: '' })
const graph = {
  nodes: ['base', 'trial'].map(id => ({ branch: 'experiments/' + id, commit: head, manifest: manifest(id) })),
  edges: [],
}
const page: TimelinePage = {
  next_cursor: 'next', incomplete: false, events: [{
    experiment_id: 'base', commit: pin, is_tip: false, committed_at: '2026-07-20T23:55:00+00:00',
    subject: '<script>ignored</script>', activities: ['results', 'journal'], omitted: 1,
    changes: [
      { path: 'results/a & b.csv', status: 'A', readable: true },
      { path: 'old.md', status: 'D', readable: false },
      { path: 'results/paper.pdf', status: 'M', readable: true },
    ],
  }],
}
let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
async function click(name: string) {
  await act(async () => {
    const button = [...host.querySelectorAll('button')].find(b => b.textContent === name)
    expect(button, name).toBeDefined()
    button!.click()
  })
  await settleFeatures(host)
}
async function change(index: number, value: string) {
  await act(async () => {
    const field = host.querySelectorAll<HTMLInputElement | HTMLSelectElement>('.timeline-filters select, .timeline-filters input')[index]
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value')!.set!.call(field, value)
    field.dispatchEvent(new Event('change', { bubbles: true }))
  })
}
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'graph').mockResolvedValue(graph)
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'timeline').mockResolvedValue(page)
  vi.spyOn(api, 'files').mockImplementation(async (_, commit) => ({ commit: commit!, files: [] }))
  vi.spyOn(api, 'commits').mockResolvedValue([head, pin].map(commit => ({
    commit, subject: 'Subject', committed_at: '2026-07-20T12:00:00Z',
  })))
  vi.spyOn(api, 'file').mockImplementation(async (id, path, commit) =>
    ({ path, commit: commit!, content: JSON.stringify(manifest(id)) }))
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
  await act(async () => root.render(<StrictMode><App /></StrictMode>))
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('loads only on demand and opens exact file and inspector revisions', async () => {
  expect(api.timeline).not.toHaveBeenCalled()
  await click('Timeline')
  expect(api.timeline).toHaveBeenCalledTimes(1)
  expect(api.files).not.toHaveBeenCalled()
  expect(host.querySelector('.timeline script')).toBeNull()
  expect(host.querySelector('time')?.textContent).toBe('23:55:00')
  expect(host.querySelector('.timeline-tags')?.textContent).toContain('Journal')
  expect(host.querySelector('.timeline-files')?.textContent).toContain('Deletedold.md')
  expect(host.querySelectorAll('.timeline-files a')).toHaveLength(2)
  expect(host.querySelector('.timeline-files a')?.getAttribute('href'))
    .toBe('/experiments/base?commit=' + pin + '&file=results%2Fa%20%26%20b.csv')
  expect(host.querySelector('.timeline-files a[download]')?.getAttribute('href')).toContain('commit=' + pin)
  await click(pin.slice(0, 10))
  expect(host.querySelector('.timeline')).toBeNull()
  expect(api.file).toHaveBeenCalledWith('base', 'experiment.json', pin, expect.any(AbortSignal))
})

it('filters selected experiments, branches, activity and inclusive dates without changing selection', async () => {
  await click('Select base')
  await click('Timeline')
  await change(0, '@selected')
  expect(api.timeline).toHaveBeenLastCalledWith(expect.objectContaining({ experiments: ['base'] }), expect.anything())
  await change(0, 'trial')
  await change(1, 'results')
  await change(2, '2026-07-01')
  await change(3, '2026-07-31')
  expect(api.timeline).toHaveBeenLastCalledWith(expect.objectContaining({
    experiments: ['trial'], activity: 'results', start: '2026-07-01', end: '2026-07-31',
  }), expect.anything())
  const calls = vi.mocked(api.timeline).mock.calls.length
  await change(3, '2026-06-30')
  expect(host.querySelector('.timeline [role="alert"]')).toBeTruthy()
  expect(api.timeline).toHaveBeenCalledTimes(calls)
  await click('Reset')
  expect(vi.mocked(api.timeline).mock.calls.at(-1)![0].experiments).toBeUndefined()
  expect(host.querySelector('.context-chip')?.textContent).toContain('base')
})

it('appends older pages, groups days and drops removed experiment actions without polling history', async () => {
  await click('Timeline')
  vi.mocked(api.timeline).mockResolvedValueOnce({ next_cursor: null, incomplete: true,
    events: [{ ...page.events[0], commit: 'c'.repeat(40), subject: 'Older' }] })
  await click('Load older commits')
  expect(api.timeline).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: 'next' }), expect.anything())
  expect(host.querySelectorAll('.timeline article')).toHaveLength(2)
  expect(host.querySelectorAll('.timeline h3')).toHaveLength(1)
  expect(host.querySelector('.timeline')?.textContent).toContain('Partial history')
  vi.mocked(api.graph).mockResolvedValueOnce({ ...graph, nodes: graph.nodes.slice(1) })
  await click('Refresh')
  expect(api.timeline).toHaveBeenCalledTimes(2)
  expect(host.querySelector('.timeline-meta')?.textContent).toContain('Branch tips changed')
  expect(host.querySelector<HTMLButtonElement>('.timeline-identity button')?.disabled).toBe(true)
  expect(host.querySelector('.timeline-files a')).toBeNull()
})

it('keeps sparse pages navigable, handles stale cursors and cancels abandoned loads', async () => {
  vi.mocked(api.timeline).mockResolvedValueOnce({ ...page, events: [] })
  await click('Timeline')
  vi.mocked(api.timeline).mockRejectedValueOnce(new Error('Timeline changed'))
  await click('Load older commits')
  expect(host.querySelector('.timeline [role="alert"]')?.textContent).toContain('Timeline changed')
  vi.mocked(api.timeline).mockReturnValueOnce(new Promise(() => {}))
  await click('Reload')
  const filterSignal = vi.mocked(api.timeline).mock.calls.at(-1)![1]
  vi.mocked(api.timeline).mockReturnValueOnce(new Promise(() => {}))
  await change(1, 'code')
  expect(filterSignal.aborted).toBe(true)
  const closeSignal = vi.mocked(api.timeline).mock.calls.at(-1)![1]
  await click('Close')
  expect(closeSignal.aborted).toBe(true)
})

it('marks the tip captured by the timeline even when the graph is behind', async () => {
  const newer = 'd'.repeat(40)
  vi.mocked(api.timeline).mockResolvedValueOnce({ ...page, events: [
    { ...page.events[0], commit: newer, is_tip: true },
    { ...page.events[0], commit: head, is_tip: false },
  ] })
  await click('Timeline')
  const rows = host.querySelectorAll('.timeline-identity')
  expect(rows[1].querySelector('small')).toBeNull()
  expect(rows[0].querySelector('small')?.textContent).toBe('Tip at scan')
})
