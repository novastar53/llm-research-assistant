// @vitest-environment jsdom
import { act, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { canvasLayout } from './canvasLayout'
import { api } from './api'
import { SharedCanvas } from './SharedCanvas'
import type { CanvasLink, CanvasSnapshot } from './types'

vi.mock('@xyflow/react', async original => ({
  ...await original<typeof import('@xyflow/react')>(),
  ReactFlow: () => <div>Graph</div>,
}))

const head = 'a'.repeat(40)
const pin = 'b'.repeat(40)
const graph = {
  nodes: ['root', 'trial'].map(id => ({ branch: 'experiments/' + id, commit: head,
    manifest: { id, title: id, description: '', parents: [] } })),
  edges: [{ source: 'root', target: 'trial', source_commit: head, relationship: 'extends' as const }],
}
const link: CanvasLink = {
  from_alias: 'lab', from_id: 'trial', from_commit: head,
  repository: '@methods', target_alias: 'methods', experiment: 'trial', commit: pin,
  relationship: 'uses_data', status: 'verified',
}
const snapshot: CanvasSnapshot = {
  repositories: ['lab', 'methods'].map(alias => ({ alias, graph })),
  links: [link, { ...link, experiment: 'other', status: 'missing_experiment' }],
}

it('isolates colliding IDs, keeps cycles outside layout and draws verified pairs only once', () => {
  const { nodes, edges, trials } = canvasLayout({ ...snapshot, links: [...snapshot.links,
    { ...link, relationship: 'extends' }, { ...link, from_alias: 'methods', target_alias: 'lab' }] })
  expect(trials.size).toEqual(4)
  expect(nodes.find(n => n.id === 'lab:trial')!.position.y)
    .toBeLessThan(nodes.find(n => n.id === 'methods:root')!.position.y)
  expect(edges.map(e => [e.source, e.target])).toEqual([
    ['lab:root','lab:trial'], ['methods:root','methods:trial'],
    ['lab:trial','methods:trial'], ['methods:trial','lab:trial'],
  ])
  expect(edges[2].style?.strokeDasharray).toBeTruthy()
  expect(edges[2].sourceHandle).toBe('cite')
  expect(edges[3].sourceHandle).toBe('cite-up')
  expect(edges[3].targetHandle).toBe('cited-up')
})

let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
  vi.spyOn(api, 'canvas').mockResolvedValue(snapshot)
  await act(async () => root.render(<StrictMode><SharedCanvas aliases={['lab','methods','other']}
    current="lab" theme="dark" onClose={() => {}} /></StrictMode>))
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
const show = () => host.querySelector<HTMLButtonElement>('.canvas-picker button')!
const toggle = () => host.querySelectorAll('input')[1].click()

it('reads only on demand, opens exact pins and removes stale graphs when selection changes', async () => {
  expect(show().disabled).toBe(true)
  await act(async () => toggle())
  expect(api.canvas).not.toHaveBeenCalled()
  await act(async () => show().click())
  expect(api.canvas).toHaveBeenCalledWith(['lab', 'methods'], expect.any(AbortSignal))
  expect(host.textContent).toContain('historical revision')
  expect(host.textContent).toContain('Experiment missing')
  expect([...host.querySelectorAll('a')].map(a => a.getAttribute('href'))).toEqual([
    '/repos/lab/experiments/trial?commit=' + head,
    '/repos/methods/experiments/trial?commit=' + pin,
    '/repos/lab/experiments/trial?commit=' + head,
  ])
  await act(async () => toggle())
  expect(host.querySelector('.canvas-view')).toBeNull()
})

it('can retry a failed snapshot without changing the selection', async () => {
  vi.mocked(api.canvas).mockRejectedValueOnce(new Error('Busy'))
  await act(async () => toggle())
  await act(async () => show().click())
  expect(host.querySelector('[role=alert]')?.textContent).toBe('Busy')
  await act(async () => show().click())
  expect(host.querySelector('.canvas-view')).toBeTruthy()
})
