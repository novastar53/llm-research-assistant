// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import App from './App'
import { api } from './api'
import type { Citation, LiteratureReport } from './types'

vi.mock('./GraphPane', () => ({
  GraphPane: ({ searchMatches, included }: { searchMatches: Set<string>; included: Set<string> }) =>
    <div id="graph" data-included={[...included].join(',')}>{[...searchMatches].join(',')}</div>,
}))

const pin = 'a'.repeat(40)
const node = (id: string, commit = pin) => ({
  manifest: { id, title: 'Experiment ' + id, description: '', parents: [] },
  branch: 'experiments/' + id, commit,
})
const citation: Citation = {
  label: 'R1', experiment_id: 'alpha', commit: pin, excerpt: 'Hado van Hasselt et al.',
  title: 'Double Q', status: 'explicit', roles: ['extension'], line: 4,
  url: '/experiments/alpha?commit=' + pin + '&file=references.md&line=4',
  identifiers: ['arxiv:1509.06461'], links: ['https://arxiv.org/abs/1509.06461v3'],
  pdfs: ['papers/a & b.pdf'], issues: [],
}
const report: LiteratureReport = {
  counts: { experiments: 3, papers: 2, references: 3, explicit: 1, unspecified: 1, review: 1, missing: 1 },
  problems: [{ experiment_id: 'gamma', commit: pin, reason: 'Missing references.md' }],
  incomplete: false, papers: [
    { id: 'arxiv:1509.06461', title: 'Double Q', references: [
      citation,
      { ...citation, label: 'R3', experiment_id: 'beta', status: 'review', roles: [],
        issues: ['Unchanged entry from a pinned parent'], links: [], pdfs: [], url: null },
    ] },
    { id: 'other', title: 'Another paper', references: [
      { ...citation, title: 'Another paper', excerpt: '<script>unsafe</script>', roles: [],
        links: [], identifiers: ['doi:10.1234/other'], status: 'unspecified', pdfs: [] },
    ] },
  ],
}

let div: HTMLDivElement
let root: ReturnType<typeof createRoot>
async function click(text: string) {
  const button = Array.from(div.querySelectorAll('button')).find(b => b.textContent === text)
  expect(button).toBeDefined()
  await act(async () => button!.click())
  await settleFeatures(div)
}
const search = (value: string) => act(async () => {
  const input = div.querySelector<HTMLInputElement>('.lit-search input')!
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
  input.dispatchEvent(new Event('input', { bubbles: true }))
})

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'graph').mockResolvedValue({
    repository: 'lab', nodes: ['alpha', 'beta', 'gamma'].map(id => node(id)), edges: [],
  })
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'literature').mockResolvedValue(report)
  vi.spyOn(api, 'files').mockResolvedValue({ commit: pin, files: [] })
  vi.spyOn(api, 'commits').mockResolvedValue([{ commit: pin, subject: 'Journal', committed_at: '2026-12-01T00:00:00Z' }])
  vi.spyOn(api, 'file').mockImplementation(async (id, path) =>
    ({ path, commit: pin, content: JSON.stringify(node(id).manifest) }))
  div = document.createElement('div')
  root = createRoot(div)
  await act(async () => root.render(<StrictMode><App /></StrictMode>))
})

afterEach(async () => {
  await act(async () => root.unmount())
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('scans on demand, links exact sources and searches without another scan', async () => {
  expect(api.literature).not.toHaveBeenCalled()
  await click('Literature')
  expect(div.querySelector('.lit-detail')?.textContent).toContain('extension')
  expect(div.querySelector('.lit-detail')?.textContent).toContain('Needs review')
  expect(div.querySelector('.lit-links a')?.getAttribute('href')).toBe(citation.url)
  expect(div.querySelector('a[download]')?.getAttribute('href')).toContain('path=papers%2Fa%20%26%20b.pdf')
  await search('HASSELT')
  expect(div.querySelectorAll('.lit-titles button')).toHaveLength(1)
  await search('10.1234/other')
  expect(div.querySelector('.lit-detail h3')?.textContent).toBe('Another paper')
  expect(div.querySelector('.lit-detail script')).toBeNull()
  await search('absent')
  expect(div.textContent).toContain('No matching references')
  expect(api.literature).toHaveBeenCalledTimes(1)
})

it('highlights exact associated tips without selecting them or retaining an advanced tip', async () => {
  await click('Literature')
  await click('Highlight on graph')
  const graph = div.querySelector('#graph')!
  expect(graph.textContent).toBe('alpha,beta')
  expect(graph.getAttribute('data-included')).toBe('')
  vi.mocked(api.graph).mockResolvedValueOnce({
    repository: 'lab', nodes: [node('alpha', 'b'.repeat(40)), node('beta'), node('gamma')], edges: [],
  })
  await click('Refresh')
  expect(graph.textContent).toBe('beta')
  expect(div.textContent).toContain('Some revisions changed')
  await click('Clear highlight')
  expect(graph.textContent).toBe('')
})

it('shows audit findings and opens the exact revision in the inspector', async () => {
  await click('Literature')
  await click('Audit · 3')
  expect(div.textContent).toContain('Missing references.md')
  expect(div.textContent).toContain('Unchanged entry from a pinned parent')
  await click('Double Q')
  await click('beta aaaaaaaa')
  expect(div.querySelector('.literature')).toBeNull()
  expect(api.file).toHaveBeenCalledWith('beta', 'experiment.json', pin, expect.any(AbortSignal))
})

it('handles failure, partial scans and cancellation', async () => {
  vi.mocked(api.literature).mockRejectedValueOnce(new Error('busy'))
    .mockResolvedValueOnce({ ...report, incomplete: true })
  await click('Literature')
  expect(div.querySelector('.literature [role=alert]')?.textContent).toContain('busy')
  await click('Rescan')
  expect(div.textContent).toContain('Partial scan')
  vi.mocked(api.literature).mockReturnValueOnce(new Promise(() => {}))
  await click('Rescan')
  const signal = vi.mocked(api.literature).mock.calls[2][0]
  await click('Close')
  expect(signal.aborted).toBe(true)
})

it('lists only committed artifacts on demand with exact, escaped reader links', async () => {
  vi.mocked(api.files).mockResolvedValueOnce({ commit: pin, files: [
    { path: 'experiment.md', kind: 'file', size: 1 },
    { path: 'blog.md', kind: 'file', size: 1 },
    { path: 'results/a & b.csv', kind: 'file', size: 1 },
    { path: 'results/paper.pdf', kind: 'file', size: 1 },
    { path: 'results/link', kind: 'symlink', size: 1 },
    { path: 'src/run.py', kind: 'file', size: 1 },
  ] })
  await click('Literature')
  expect(api.files).not.toHaveBeenCalled()
  await click('▸ Journal, blog and results')
  expect(api.files).toHaveBeenCalledTimes(1)
  expect(api.files).toHaveBeenCalledWith('alpha', pin, expect.any(AbortSignal))
  const links = [...div.querySelectorAll<HTMLAnchorElement>('.lit-artifacts a')]
  expect(links.map(link => link.textContent)).toEqual([
    'blog.md', 'experiment.md', 'results/a & b.csv', 'Download results/paper.pdf',
  ])
  expect(links[2].getAttribute('href')).toBe('/experiments/alpha?commit=' + pin + '&file=results%2Fa%20%26%20b.csv')
  expect(links[3].hasAttribute('download')).toBe(true)
  expect(new URL(links[3].href).searchParams.get('commit')).toBe(pin)
})

it('rejects mismatched artifact listings and cancels pending requests when leaving a paper', async () => {
  vi.mocked(api.files).mockResolvedValueOnce({ commit: 'b'.repeat(40),
    files: [{ path: 'blog.md', kind: 'file', size: 1 }] })
  await click('Literature')
  await click('▸ Journal, blog and results')
  expect(div.querySelector('.lit-detail [role="alert"]')?.textContent).toContain('revision unavailable')
  expect(div.querySelector('.lit-artifacts')).toBeNull()
  await click('▾ Journal, blog and results')
  vi.mocked(api.files).mockReturnValueOnce(new Promise(() => {}))
  await click('▸ Journal, blog and results')
  const signal = vi.mocked(api.files).mock.calls.at(-1)![2]!
  await search('another')
  expect(signal.aborted).toBe(true)
})
