// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import App from './App'
import { api } from './api'
import { matchPapers, PAGE_SIZE, paperLayout } from './literatureGraph'
import type { Citation, Graph, LiteratureReport, Paper } from './types'

const pin = 'a'.repeat(40)
const graph: Graph = {
  nodes: ['base', 'trial', 'other'].map(id => ({
    branch: 'experiments/' + id, commit: pin, manifest: { id, title: id, description: '', parents: [] },
  })),
  edges: [{ source: 'base', target: 'trial', source_commit: pin, relationship: 'replicates' }],
}
function citation(experiment_id: string, status: Citation['status']): Citation {
  return {
    experiment_id, commit: pin, status, roles: status === 'explicit' ? ['extension'] : [],
    label: 'R1', title: 'Study', identifiers: [], issues: [], pdfs: [], links: [],
    line: 1, url: null, excerpt: 'A study',
  }
}
const shared: Paper = {
  id: 'arxiv:1509.06461', title: 'Shared study',
  references: [citation('trial', 'unspecified'), citation('base', 'explicit')],
}
const review: Paper = {
  id: 'entry:base:2', title: 'Ambiguous source', references: [citation('base', 'review')],
}
function report(papers = [review, shared]): LiteratureReport {
  return {
    papers, incomplete: false, problems: [],
    counts: { experiments: 3, papers: papers.length, references: 3, review: 1,
      explicit: 1, unspecified: 1, missing: 0 },
  }
}

it('keeps uncertain duplicates conservative and groups exact tip matches only', () => {
  const mixed = { ...shared, references: [...shared.references, citation('base', 'review'),
    citation('trial', 'unspecified'), { ...citation('other', 'explicit'), commit: 'b'.repeat(40) }] }
  const { stale, sources } = matchPapers(graph, report([mixed]))
  expect(stale).toBe(true)
  const layout = paperLayout(graph, sources, 'literature', undefined, 0)
  expect(layout.links).toHaveLength(2)
  expect(layout.links.find(e => e.target === 'base')?.label).toBe('Needs review')
  expect(layout.links.find(e => e.target === 'trial')?.label).toBe('Unspecified')
  expect(layout.experiments.map(n => n.id)).not.toContain('other')
})

it('pages and focuses papers without clipping cited experiments or adding hidden lineage', () => {
  const papers = Array.from({ length: PAGE_SIZE + 1 }, (_, i) => ({ ...shared, id: 'doi:10.1234/' + i }))
  const { sources } = matchPapers(graph, report(papers))
  const first = paperLayout(graph, sources, 'literature', undefined, 0)
  expect(first.papers).toHaveLength(PAGE_SIZE)
  expect(first.links).toHaveLength(PAGE_SIZE * 2)
  expect(new Set(first.papers.map(p => p.position.y)).size).toBe(PAGE_SIZE)
  const last = papers[PAGE_SIZE]
  expect(paperLayout(graph, sources, 'literature', undefined, 1).papers[0].paper).toBe(last)
  const visible = { nodes: [graph.nodes[0], graph.nodes[2]], edges: [] }
  const focused = paperLayout(visible, sources, 'combined', last.id, 1)
  expect(focused.experiments.map(p => p.id)).toEqual(['base', 'other'])
  expect(focused.links.map(e => e.target)).toEqual(['base'])
  expect(focused.papers[0].id).toBe('paper:' + last.id)
})

let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
function view(mode: string) {
  return act(async () => {
    const input = host.querySelector<HTMLSelectElement>('[aria-label="Graph view"]')!
    input.value = mode
    input.dispatchEvent(new Event('change', { bubbles: true }))
  })
}
function click(text: string) {
  return act(async () => {
    const button = [...host.querySelectorAll('button')].find(b => b.textContent === text)
    expect(button, text).toBeDefined()
    button!.click()
  })
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('DOMMatrixReadOnly', class { m22 = 1 })
  vi.stubGlobal('ResizeObserver', class {
    constructor(private notify: (entries: { target: Element }[]) => void) {}
    observe(target: Element) { queueMicrotask(() => this.notify([{ target }])) }
    unobserve() {}
    disconnect() {}
  })
  // jsdom supplies no layout. Supply dimensions to React Flow's real node renderer.
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
    return parseInt(this.style.width) || 900
  })
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return parseInt(this.style.height) || 600
  })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return new DOMRect(0, 0, this.offsetWidth, this.offsetHeight)
  })
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'graph').mockResolvedValue(graph)
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'literature').mockResolvedValue(report())
  vi.spyOn(api, 'files').mockResolvedValue({ commit: pin, files: [] })
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('shares a lazy scan, isolates paper clicks, and shows lineage only in Combined and Experiments', async () => {
  await act(async () => root.render(<StrictMode><App /></StrictMode>))
  expect(api.literature).not.toHaveBeenCalled()
  expect(host.querySelectorAll('.exp-node')).toHaveLength(3)
  await view('literature')
  expect(host.querySelectorAll('.paper-card')).toHaveLength(2)
  expect(host.querySelectorAll('.exp-node')).toHaveLength(2)
  expect(host.querySelectorAll('.react-flow__edge-smoothstep')).toHaveLength(0)
  expect(host.querySelectorAll('.citation-path')).toHaveLength(3)
  expect(host.querySelector('.citation-path[data-status="explicit"]')?.textContent).toContain('extension')
  expect(host.querySelector('.citation-path[data-status="unspecified"]')).toBeTruthy()
  expect(host.querySelector('.citation-path[data-status="review"]')).toBeTruthy()
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Open paper Shared study"]')!.click())
  expect(host.querySelector('.lit-detail h3')?.textContent).toBe(shared.title)
  expect(api.files).not.toHaveBeenCalled()
  expect(host.querySelector('.app__side')).toBeNull()
  await click('View connections')
  expect(host.querySelectorAll('.paper-card')).toHaveLength(1)
  await view('combined')
  expect(host.querySelectorAll('.exp-node')).toHaveLength(3)
  expect(host.querySelectorAll('.citation-path')).toHaveLength(2)
  expect(host.querySelectorAll('.react-flow__edge-smoothstep')).toHaveLength(1)
  await click('All papers')
  expect(host.querySelectorAll('.paper-card')).toHaveLength(2)
  expect(api.literature).toHaveBeenCalledTimes(1)
  await view('experiments')
  expect(host.querySelector('.paper-card')).toBeNull()
  expect(host.querySelectorAll('.react-flow__edge-smoothstep')).toHaveLength(1)
})

it('drops outdated connections after live refresh and recovers from a failed rescan', async () => {
  await act(async () => root.render(<App />))
  await view('literature')
  vi.mocked(api.graph).mockResolvedValueOnce({ ...graph, nodes: graph.nodes.slice(1), edges: [] })
  await click('Refresh')
  expect(host.querySelectorAll('.citation-path')).toHaveLength(1)
  expect(host.textContent).toContain('Revisions differ')
  expect(api.literature).toHaveBeenCalledTimes(1)
  vi.mocked(api.literature).mockRejectedValueOnce(new Error('Busy'))
  await click('Rescan papers')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('Busy')
  expect(host.querySelector('.paper-card')).toBeNull()
  vi.mocked(api.literature).mockResolvedValueOnce({ ...report([]), incomplete: true })
  await click('Rescan papers')
  expect(host.textContent).toContain('Partial scan')
  expect(host.textContent).toContain('No papers')
})

it('respects collapsed branches in Combined while Literature can still inspect all citing tips', async () => {
  await act(async () => root.render(<App />))
  await view('combined')
  await click('Collapse all')
  expect(host.querySelectorAll('.exp-node')).toHaveLength(2)
  expect(host.querySelectorAll('.citation-path')).toHaveLength(2)
  await view('literature')
  expect(host.querySelectorAll('.citation-path')).toHaveLength(3)
  await view('combined')
  expect(host.querySelectorAll('.exp-node')).toHaveLength(2)
  await click('Expand all')
  expect(host.querySelectorAll('.citation-path')).toHaveLength(3)
  expect(api.literature).toHaveBeenCalledTimes(1)
})

it('does not add a deleted experiment from a cached paper or audit finding to shared selection', async () => {
  vi.mocked(api.literature).mockResolvedValueOnce({ ...report(),
    problems: [{ experiment_id: 'base', commit: pin, reason: 'File inventory unavailable' }],
  })
  await act(async () => root.render(<App />))
  await view('literature')
  vi.mocked(api.graph).mockResolvedValueOnce({ ...graph, nodes: graph.nodes.slice(1), edges: [] })
  await click('Refresh')
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Open paper Shared study"]')!.click())
  await click('base aaaaaaaa')
  expect(host.querySelector('.context-bar')?.textContent).not.toContain('Copy research context')
  expect(host.querySelector('.lit-detail')?.textContent).toContain('Experiment unavailable')
  expect(host.querySelector('.lit-pin')?.hasAttribute('disabled')).toBe(false)
  await click('Audit · 3')
  await click('base · aaaaaaaa')
  expect(host.querySelector('.context-bar')?.textContent).not.toContain('Copy research context')
  expect(host.querySelector('.lit-audit')?.textContent).toContain('Experiment unavailable')
})

it('still opens artifacts at the captured commit when an existing branch advances', async () => {
  await act(async () => root.render(<App />))
  await view('literature')
  const advanced = { ...graph.nodes[1], commit: 'b'.repeat(40) }
  vi.mocked(api.graph).mockResolvedValueOnce({ ...graph, nodes: [graph.nodes[0], advanced, graph.nodes[2]] })
  await click('Refresh')
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="Open paper Shared study"]')!.click())
  expect(host.querySelector('.lit-detail')?.textContent).toContain('Snapshot differs from current tip')
  expect(host.querySelector<HTMLButtonElement>('.lit-pin')?.disabled).toBe(false)
  await click('▸ Journal, blog and results')
  expect(api.files).toHaveBeenCalledWith('trial', pin, expect.any(AbortSignal))
})
