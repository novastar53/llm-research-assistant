// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import App from './App'
import { api, ApiClientError } from './api'
import type { RunIndicator } from './runIndicators'

vi.mock('./GraphPane', () => ({
  GraphPane: ({ runIndicators }: { runIndicators?: Map<string, RunIndicator> }) =>
    <div id="snapshot">{runIndicators?.get('alpha')?.label}</div>,
}))

const old = 'a'.repeat(40)
const head = 'b'.repeat(40)
const manifest = (id: string) => ({ id, title: 'Study ' + id, description: '', parents: [] })
const base = {
  experiment_id: 'alpha', source_commit: old, run_id: 'pilot-1', host: 'gpu',
  state: 'running', start_at: '2026-12-01T10:00:00Z', finish_at: null, exit_status: null,
}
const runs = [
  { ...base, state: 'failed', host: 'local', run_id: 'failed', source_commit: head,
    start_at: '2026-12-02T10:00:00Z', finish_at: '2026-12-02T10:00:22Z', exit_status: 4 },
  { ...base, experiment_id: 'beta', state: null, run_id: 'unsafe; echo', start_at: null },
  base,
]
let div: HTMLDivElement
let root: ReturnType<typeof createRoot>
const button = (label: string) => Array.from(div.querySelectorAll('button')).find(b => b.textContent === label)
async function click(label: string) {
  await act(async () => { button(label)!.click() })
  await settleFeatures(div)
}
const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(30000) })
const rows = () => div.querySelectorAll('tbody tr')

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-01T10:05:12Z'))
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  div = document.createElement('div')
  root = createRoot(div)
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'graph').mockResolvedValue({
    nodes: ['alpha', 'beta'].map(id => ({ manifest: manifest(id), branch: 'experiments/' + id, commit: head })),
    edges: [], monitor_runs: true, repository: 'sample',
  })
  vi.spyOn(api, 'dashboard').mockResolvedValue({ runs, unverified_count: 2 })
  vi.spyOn(api, 'commits').mockResolvedValue([head, old].map(commit => ({
    commit, committed_at: '2026-12-01T00:00:00Z', subject: 'Study',
  })))
  vi.spyOn(api, 'files').mockImplementation(async (_, commit) => ({ commit: commit!, files: [] }))
  vi.spyOn(api, 'file').mockImplementation(async (id, path, commit) => ({
    path, commit: commit!, content: JSON.stringify(manifest(id)),
  }))
})

afterEach(async () => {
  await act(async () => root.unmount())
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it('requires opt-in and never contacts rex on graph load', async () => {
  vi.mocked(api.graph).mockResolvedValue({ nodes: [], edges: [], monitor_runs: false })
  await act(async () => root.render(<App />))
  expect(button('Runs')).toBeUndefined()
  expect(api.dashboard).not.toHaveBeenCalled()
})

it('filters all experiments, copies only safe commands and opens the verified historical source', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  await act(async () => root.render(<App />))
  expect(api.dashboard).not.toHaveBeenCalled()
  await click('Runs')
  expect(rows()).toHaveLength(3)
  expect(rows()[0].textContent).toContain('pilot-1')
  expect(rows()[0].textContent).toContain('5m 12s')
  expect(rows()[1].textContent).toContain('Exit 4')
  expect(rows()[2].textContent).not.toContain('Copy command')
  expect(div.textContent).toContain('2 unverified')
  await click('Copy command')
  expect(writeText).toHaveBeenCalledWith('rex stream pilot-1')
  const choose = (index: number, value: string) => act(async () => {
    const select = div.querySelectorAll<HTMLSelectElement>('.run-dashboard select')[index]
    select.value = value
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await choose(0, 'alpha')
  expect(rows()).toHaveLength(2)
  await choose(1, 'gpu')
  expect(rows()).toHaveLength(1)
  await choose(2, 'failed')
  expect(div.textContent).toContain('No runs match')
  await click('Clear filters')
  expect(rows()).toHaveLength(3)
  await click(old.slice(0, 12))
  expect(div.querySelector('.run-dashboard')).toBeNull()
  expect(div.querySelector('.inspector h2')?.textContent).toBe('Study alpha')
  expect(api.file).toHaveBeenCalledWith('alpha', 'experiment.json', old, expect.any(AbortSignal))
  expect(div.querySelector('#snapshot')?.textContent).toContain('1 running · 1 failed')
  await tick()
  expect(api.dashboard).toHaveBeenCalledTimes(1)
})

it('suspends hidden checks, retains stale results on error, replaces snapshots and aborts on close', async () => {
  await act(async () => root.render(<App />))
  await click('Runs')
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  await tick()
  expect(api.dashboard).toHaveBeenCalledTimes(1)
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  vi.mocked(api.dashboard).mockRejectedValueOnce(new Error('Unavailable'))
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(div.textContent).toContain('Stale results')
  expect(rows()).toHaveLength(3)
  vi.mocked(api.dashboard).mockResolvedValueOnce({ runs: [], unverified_count: 0 })
  await click('Refresh runs')
  expect(div.textContent).toContain('No verified runs')
  expect(div.querySelector('#snapshot')?.textContent).toBe('')
  vi.mocked(api.dashboard).mockReturnValueOnce(new Promise(() => {}))
  await tick()
  await tick()
  expect(api.dashboard).toHaveBeenCalledTimes(4)
  const signal = vi.mocked(api.dashboard).mock.calls[3][0]
  await click('Close')
  expect(signal.aborted).toBe(true)
  await tick()
  expect(api.dashboard).toHaveBeenCalledTimes(4)
})

it('pages and searches the snapshot locally and only rechecks visible history on demand', async () => {
  const history = Array.from({ length: 45 }, (_, i) => ({
    ...base, state: 'completed', run_id: 'job-' + String(i).padStart(2, '0'),
    host: i === 42 ? 'cluster' : 'gpu', source_commit: i === 42 ? head : old,
  }))
  vi.mocked(api.dashboard).mockResolvedValue({
    runs: history, unverified_count: 0, pending_count: 4, overflow_count: 2,
  })
  await act(async () => root.render(<App />))
  await click('Runs')
  expect(rows()).toHaveLength(20)
  expect(div.textContent).toContain('4 repository records awaiting')
  expect(div.textContent).toContain('2 records exceed')
  await click('Next')
  await click('Next')
  expect(rows()).toHaveLength(5)
  expect(rows()[0].textContent).toContain('job-40')
  await click('Previous')
  expect(rows()[0].textContent).toContain('job-20')
  const search = (value: string) => act(async () => {
    const input = div.querySelector<HTMLInputElement>('.run-dashboard input[type=search]')!
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await search('ALPHA')
  expect(rows()[0].textContent).toContain('job-00')
  for (const query of ['cluster', 'JOB-42', head.slice(0, 10)]) {
    await search(query)
    expect(rows()).toHaveLength(1)
    expect(rows()[0].textContent).toContain('job-42')
  }
  expect(api.dashboard).toHaveBeenCalledTimes(1)
  await click('Refresh runs')
  expect(api.dashboard).toHaveBeenLastCalledWith(expect.any(AbortSignal), ['job-42'])
  await tick()
  expect(api.dashboard).toHaveBeenLastCalledWith(expect.any(AbortSignal), [])
  await click('Clear filters')
  await click('Next')
  vi.mocked(api.dashboard).mockResolvedValueOnce({ runs: history.slice(0, 2), unverified_count: 0 })
  await click('Check next batch')
  expect(api.dashboard).toHaveBeenLastCalledWith(expect.any(AbortSignal), [])
  expect(rows()).toHaveLength(2)
  expect(button('Next')).toBeUndefined()
})

it('retries a busy manual page refresh with the same IDs only until it succeeds', async () => {
  await act(async () => root.render(<App />))
  await click('Runs')
  vi.mocked(api.dashboard).mockRejectedValueOnce(new ApiClientError(429, { code: 'busy', message: 'Busy' }))
  await click('Refresh runs')
  const ids = vi.mocked(api.dashboard).mock.calls[1][1]
  expect(ids).toHaveLength(3)
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(api.dashboard).toHaveBeenLastCalledWith(expect.any(AbortSignal), ids)
  await tick()
  expect(api.dashboard).toHaveBeenLastCalledWith(expect.any(AbortSignal), [])
})

it('only samples the requested run, pauses when hidden and stops at the final sample', async () => {
  const result = { ...base, running: true, samples: [{ step: 1, loss: 0.8 }, { step: 2, loss: 0.4 }],
    gpus: [{ index: 0, utilization: 71, used_mib: 12, total_mib: 500 }] }
  const poll = vi.spyOn(api, 'progress').mockResolvedValue(result)
  await act(async () => root.render(<App />))
  await click('Runs')
  expect(poll).not.toHaveBeenCalled()
  await click('Progress')
  expect(poll).toHaveBeenCalledWith('pilot-1', expect.any(AbortSignal))
  expect(div.querySelector('.run-progress svg')?.getAttribute('aria-label')).toContain('loss by step')
  expect(div.textContent).toContain('71%')
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await tick()
  expect(poll).toHaveBeenCalledTimes(1)
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  poll.mockResolvedValue({ ...result, running: false, gpus: [] })
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await tick()
  expect(poll).toHaveBeenCalledTimes(2)
  expect(div.textContent).toContain('Final sample')
  await click('Hide progress')
  expect(div.querySelector('.run-progress')).toBeNull()
})

it('shows partial cost coverage and never fetches costs before the tab opens', async () => {
  const totals = { rentals: 2, billed_count: 1, estimated_usd: '2', billed_usd: '0.56' }
  const costs = vi.spyOn(api, 'costs').mockResolvedValue({
    totals, skipped: 0, experiments: [{ ...totals, experiment_id: 'alpha' }], projects: [], runs: [],
  })
  await act(async () => root.render(<App />))
  await click('Runs')
  expect(costs).not.toHaveBeenCalled()
  await click('Costs')
  expect(div.textContent).toContain('Billed $0.56 (1/2 reported)')
  expect(div.textContent).toContain('Estimated $2.00')
  await tick()
  expect(costs).toHaveBeenCalledTimes(1)
  await click('Back to runs')
  expect(rows()).toHaveLength(3)
})
