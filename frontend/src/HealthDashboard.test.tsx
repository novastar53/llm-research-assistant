// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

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
  expect(api.files).toHaveBeenCalledWith('base', pin, expect.any(AbortSignal))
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
