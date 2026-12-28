// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import App from './App'
import { api } from './api'
import type { HealthReport } from './types'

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
const url = '/experiments/base?commit=' + pin + '&file=experiment.md&line=7'
const report: HealthReport = {
  inactive_days: 30, run_check: { status: 'off' },
  counts: { experiments: 2, scanned: 2, affected: 2, errors: 1, warnings: 1, info: 0 },
  revisions: { base: pin, trial: head }, incomplete: false,
  findings: [{
    code: 'missing_results', severity: 'warning', experiment_id: 'trial', commit: head,
    message: 'Missing results.', path: 'results/', line: null, target: null, url: null,
  }, {
    code: 'broken_link', severity: 'error', experiment_id: 'base', commit: pin,
    message: 'Missing link.', path: 'experiment.md', line: 7, target: '<script>bad</script>', url,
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
    const field = host.querySelectorAll<HTMLInputElement | HTMLSelectElement>('.health-controls select')[index]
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
  vi.spyOn(api, 'audit').mockResolvedValue(report)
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

it('scans on demand, orders by severity and opens the exact source and experiment snapshot', async () => {
  expect(api.audit).not.toHaveBeenCalled()
  await click('Health')
  expect(api.audit).toHaveBeenCalledTimes(1)
  expect(api.files).not.toHaveBeenCalled()
  expect(host.querySelector('.health')?.textContent).toContain('graph and report differ')
  expect(host.querySelector('.health-feed li')?.textContent).toContain('Missing link.')
  expect(host.querySelector('.health script')).toBeNull()
  expect(host.querySelector('.health a')?.getAttribute('href')).toBe(url)
  await click('Inspect')
  expect(host.querySelector('.health')).toBeNull()
  expect(api.file).toHaveBeenCalledWith('base', 'experiment.json', pin, expect.any(AbortSignal))
})

it('filters locally and rescans only by request', async () => {
  await click('Health')
  await click('Warnings 1')
  expect(host.querySelectorAll('.health li')).toHaveLength(1)
  expect(host.querySelector('.health li')?.textContent).toContain('trial')
  await change(0, 'base')
  expect(host.querySelector('.health-feed')?.textContent).toContain('No findings match')
  await click('All findings 2')
  await change(1, 'broken_link')
  expect(host.querySelectorAll('.health li')).toHaveLength(1)
  expect(api.audit).toHaveBeenCalledTimes(1)
  await click('Rescan')
  expect(host.querySelectorAll('.health li')).toHaveLength(2)
  expect(api.audit).toHaveBeenCalledTimes(2)
})

it('distinguishes failed, incomplete and clean scans and allows retry', async () => {
  const clean = { ...report, findings: [], counts: { ...report.counts, affected: 0, errors: 0, warnings: 0 } }
  vi.mocked(api.audit).mockRejectedValueOnce(new Error('Scan failed'))
    .mockResolvedValueOnce({ ...clean, incomplete: true }).mockResolvedValueOnce(clean)
  await click('Health')
  expect(host.querySelector('.health [role=alert]')?.textContent).toBe('Scan failed')
  await click('Rescan')
  expect(host.querySelector('.health [role=alert]')?.textContent).toContain('Partial report')
  expect(host.querySelector('.health')?.textContent).not.toContain('No issues found')
  await click('Rescan')
  expect(host.querySelector('.health')?.textContent).toContain('No issues found')
})

it('aborts pending requests on close and disables navigation to missing experiments', async () => {
  vi.mocked(api.audit).mockImplementationOnce(() => new Promise(() => {})).mockResolvedValueOnce({
    ...report, revisions: { removed: pin }, findings: [{ ...report.findings[1], experiment_id: 'removed' }],
  })
  await click('Health')
  await click('Close')
  expect(vi.mocked(api.audit).mock.calls[0][0].aborted).toBe(true)
  await click('Health')
  expect(host.querySelector<HTMLButtonElement>('.health-feed button')?.disabled).toBe(true)
  expect(host.querySelector('.health a')).toBeNull()
})

it('bounds the list and expands without requesting another scan', async () => {
  vi.mocked(api.audit).mockResolvedValueOnce({
    ...report, counts: { ...report.counts, errors: 51, warnings: 0, affected: 1 },
    findings: Array.from({ length: 51 }, (_, i) => ({ ...report.findings[1], target: 'plot-' + i })),
  })
  await click('Health')
  expect(host.querySelectorAll('.health li')).toHaveLength(50)
  await click('Show more (1 left)')
  expect(host.querySelectorAll('.health li')).toHaveLength(51)
  expect(api.audit).toHaveBeenCalledTimes(1)
})

async function setDays(value: string) {
  await act(async () => {
    const field = host.querySelector<HTMLInputElement>('.health-scan input')!
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field, value)
    field.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

it('applies the inactivity threshold on rescan and never enables rex implicitly', async () => {
  await click('Health')
  expect(api.audit).toHaveBeenCalledWith(expect.any(AbortSignal), 30, false)
  expect(host.querySelector('.health-scan')?.textContent).not.toContain('Scan with rex')
  await setDays('0')
  expect(host.querySelector<HTMLButtonElement>('.health-scan button')?.disabled).toBe(true)
  await setDays('14')
  expect(api.audit).toHaveBeenCalledTimes(1)
  expect(host.querySelector('.health-summary')?.textContent).toContain('threshold 30 days')
  vi.mocked(api.audit).mockResolvedValueOnce({ ...report, inactive_days: 14 })
  await click('Rescan')
  expect(api.audit).toHaveBeenLastCalledWith(expect.any(AbortSignal), 14, false)
  expect(host.querySelector('.health-summary')?.textContent).toContain('threshold 14 days')
})

it('checks rex only on explicit request and shows incomplete run coverage and source pin', async () => {
  vi.mocked(api.graph).mockResolvedValue({ ...graph, monitor_runs: true })
  await click('Refresh')
  await click('Health')
  expect(api.audit).toHaveBeenCalledWith(expect.any(AbortSignal), 30, false)
  vi.mocked(api.audit).mockResolvedValueOnce({
    ...report, incomplete: true, run_check: { status: 'partial', pending: 7, checked: 1, overflow: 0, unverified: 2 },
    findings: [{ ...report.findings[0], code: 'unlinked_run', run_id: 'cpu-1', evidence_commit: pin }],
  })
  await click('Scan with rex')
  expect(api.audit).toHaveBeenLastCalledWith(expect.any(AbortSignal), 30, true)
  expect(host.querySelector('.health')?.textContent).toContain('7 pending')
  expect(host.querySelector('.health')?.textContent).toContain('2 unverified')
  await change(1, 'unlinked_run')
  expect(api.audit).toHaveBeenCalledTimes(2)
  await click('Run source ' + pin.slice(0, 10))
  expect(api.file).toHaveBeenCalledWith('trial', 'experiment.json', pin, expect.any(AbortSignal))
})

it('opens both parent revisions with the parent ID and the document at the scanned tip', async () => {
  vi.mocked(api.audit).mockResolvedValue({
    ...report, findings: [
      { ...report.findings[0], code: 'parent_advanced', parent_id: 'base', parent_pin: pin, evidence_commit: head },
      { ...report.findings[0], code: 'blog_behind', path: 'blog.md', evidence_commit: pin,
        url: '/experiments/trial?commit=' + head + '&file=blog.md' },
    ],
  })
  await click('Health')
  expect(host.querySelector('.health-evidence a')?.textContent?.trim()).toBe('Open blog.md')
  expect(host.querySelector('.health-evidence a')?.getAttribute('href')).toContain('commit=' + head)
  await click('Pinned parent ' + pin.slice(0, 10))
  expect(api.file).toHaveBeenCalledWith('base', 'experiment.json', pin, expect.any(AbortSignal))
  await click('Health')
  await click('Newer parent ' + head.slice(0, 10))
  expect(api.file).toHaveBeenCalledWith('base', 'experiment.json', head, expect.any(AbortSignal))
  await click('Health')
  await click('Results commit ' + pin.slice(0, 10))
  expect(api.file).toHaveBeenCalledWith('trial', 'experiment.json', pin, expect.any(AbortSignal))
})
