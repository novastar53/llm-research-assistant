// @vitest-environment jsdom
import { act, StrictMode, type ComponentType } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { canvasLayout, type Card } from './canvasLayout'
import { api, ApiClientError } from './api'
import App from './App'
import { route } from './workspace'
import { layoutGraph } from './layout'
import type { CanvasLink, CanvasSnapshot } from './types'

const flow = vi.hoisted(() => ({ fitView: vi.fn(), fitBounds: vi.fn() }))
vi.mock('@xyflow/react', async original => {
  const { useLayoutEffect } = await import('react')
  return {
    ...await original<typeof import('@xyflow/react')>(),
    ReactFlow: ({ nodes, edges, onNodeClick, nodeTypes, onInit }: {
      nodes: Card[]
      nodeTypes: { region: ComponentType<{ data: Card['data'] }> }
      edges: { id: string }[]
      onNodeClick: (event: unknown, node: unknown) => void
      onInit: (instance: typeof flow) => void
    }) => {
      useLayoutEffect(() => { onInit(flow) }, [onInit])
      return <div className="flow">
        {nodes.map(node => <div key={node.id} onClick={event => onNodeClick(event, node)}>
          {node.type === 'region' ? <nodeTypes.region data={node.data} /> : <button>{node.id}</button>}
        </div>)}
        {edges.map(edge => <span key={edge.id}>{edge.id}</span>)}
      </div>
    },
  }
})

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

it('reuses active nodes and removes links hidden by a collapsed local branch', () => {
  function project(visible: typeof graph) {
    return canvasLayout(snapshot, { alias: 'lab', visible, positions: layoutGraph(visible) })
  }
  const visible = project(graph)
  expect(visible.nodes.map(node => node.id)).toEqual(['region/lab', 'region/methods', 'methods:root', 'methods:trial'])
  expect(visible.edges.at(-1)).toMatchObject({ source: 'trial', target: 'methods:trial' })
  expect(project({ nodes: graph.nodes.slice(0, 1), edges: [] }).edges).toHaveLength(1)
})

let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
async function mount() {
  await act(async () => root.render(<StrictMode><App /></StrictMode>))
  await settle()
}
async function settle() {
  await act(async () => { await vi.advanceTimersByTimeAsync(150) })
}
beforeEach(() => {
  vi.useFakeTimers()
  flow.fitBounds.mockClear()
  flow.fitView.mockClear()
  vi.stubGlobal('requestAnimationFrame', (fn: () => void) => window.setTimeout(fn, 0))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id))
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  route.alias = 'lab'
  localStorage.clear()
  sessionStorage.clear()
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
  vi.spyOn(api, 'repositories').mockResolvedValue(['lab','methods'])
  vi.spyOn(api, 'graph').mockResolvedValue(graph)
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'canvas').mockResolvedValue(snapshot)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  history.replaceState(null, '', '/')
  route.alias = ''
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
const trigger = () => host.querySelector<HTMLButtonElement>('.repository-picker')!
const menu = () => host.querySelector<HTMLDivElement>('.canvas-picker')!
const choices = () => menu().querySelectorAll<HTMLInputElement>('input')
async function toggle(index = 1) {
  if (menu().hidden) await act(async () => trigger().click())
  await act(async () => choices()[index].click())
  await settle()
}
const cards = () => [...host.querySelectorAll('.flow button:not(.canvas-region)')].map(btn => btn.textContent)

it('renders both graphs on one main canvas and opens verified revision links', async () => {
  await mount()
  expect(api.canvas).not.toHaveBeenCalled()
  expect(cards()).toEqual(['root', 'trial'])
  expect(menu().hidden).toBe(true)
  expect(choices()[0].checked).toBe(true)
  expect(choices()[0].disabled).toBe(true)
  expect(choices()[1].checked).toBe(false)
  await toggle()
  expect(menu().hidden).toBe(false)
  expect(api.canvas).toHaveBeenCalledTimes(1)
  expect(api.canvas).toHaveBeenCalledWith(['lab', 'methods'], expect.any(AbortSignal))
  expect(host.querySelectorAll('.flow')).toHaveLength(1)
  expect(host.querySelector('dialog')).toBeNull()
  expect(cards()).toEqual(['root', 'trial', 'methods:root', 'methods:trial'])
  expect(host.textContent).toContain('historical revision')
  expect(host.textContent).toContain('Experiment missing')
  expect([...host.querySelectorAll('.canvas-ref a')].map(a => a.getAttribute('href'))).toEqual([
    '/repos/lab/experiments/trial?commit=' + head,
    '/repos/methods/experiments/trial?commit=' + pin,
    '/repos/lab/experiments/trial?commit=' + head,
  ])
  await toggle()
  expect(cards()).toEqual(['root', 'trial'])
  expect(host.querySelector('.canvas-ref')).toBeNull()
  await act(async () => root.unmount())
  root = createRoot(host)
  await mount()
  expect(api.canvas).toHaveBeenCalledTimes(1)
  expect(cards()).toEqual(['root', 'trial'])
  await toggle()
  await settle()
  expect(cards()).toContain('methods:trial')
})

it('centers the clicked repository once after activation and retains the visible group', async () => {
  await mount()
  await toggle()
  const box = host.querySelector<HTMLAnchorElement>('a.canvas-region')!
  expect(box.getAttribute('aria-label')).toBe('Activate repository methods')
  expect(box.draggable).toBe(false)
  expect(box.pathname).toBe('/repos/methods')
  expect(box.hash).toBe('#fit-repository')
  expect(menu().querySelector('a')!.hash).toBe('')
  expect(box.querySelector('strong')?.textContent).toBe('methods')
  expect(host.querySelector('button.canvas-region strong')?.textContent).toBe('lab')
  expect(host.querySelector('button.canvas-region span')?.textContent).toBe('Active')

  // A same-tab repository link starts a new app instance with the target alias.
  await act(async () => root.unmount())
  history.replaceState(null, '', box.href)
  route.alias = 'methods'
  vi.mocked(api.canvas).mockResolvedValue({ repositories: [...snapshot.repositories].reverse(), links: [] })
  root = createRoot(host)
  await mount()
  expect(api.canvas).toHaveBeenLastCalledWith(['methods', 'lab'], expect.any(AbortSignal))
  expect(choices()[0].checked).toBe(true)
  expect(choices()[1].disabled).toBe(true)
  expect(host.querySelector('button.canvas-region strong')?.textContent).toBe('methods')
  expect(host.querySelector('a.canvas-region')?.getAttribute('href')).toBe('/repos/lab#fit-repository')
  await settle()
  expect(location.hash).toBe('')
  expect(flow.fitBounds).toHaveBeenCalledTimes(1)
  expect(flow.fitBounds).toHaveBeenCalledWith(
    { x: -40, y: -64, width: 528, height: 248 }, expect.objectContaining({ padding: 0.1 }))
  vi.mocked(api.graph).mockResolvedValue({ ...graph })
  const refresh = [...host.querySelectorAll('button')].find(btn => btn.textContent === 'Refresh')!
  await act(async () => refresh.click())
  await settle()
  await settle()
  expect(flow.fitBounds).toHaveBeenCalledTimes(1)
})

it('recenters the active box without reloading it or changing the checked repositories', async () => {
  await mount()
  await toggle()
  await settle()
  expect(flow.fitBounds).not.toHaveBeenCalled()
  const calls = vi.mocked(api.graph).mock.calls.length
  for (const count of [1, 2]) {
    await act(async () => host.querySelector<HTMLButtonElement>('button.canvas-region')!.click())
    await settle()
    expect(flow.fitBounds).toHaveBeenCalledTimes(count)
  }
  expect(api.graph).toHaveBeenCalledTimes(calls)
  expect(api.canvas).toHaveBeenCalledTimes(1)
  expect(choices()[1].checked).toBe(true)
})

it('preserves active graph when loading fails and retries with Refresh', async () => {
  vi.mocked(api.canvas).mockRejectedValueOnce(new Error('Busy'))
  await mount()
  await toggle()
  expect(host.querySelector('[role=alert]')?.textContent).toBe('Busy')
  expect(cards()).toEqual(['root', 'trial'])
  const refresh = [...host.querySelectorAll('button')].find(btn => btn.textContent === 'Refresh')!
  vi.mocked(api.graph).mockResolvedValue({ ...graph })
  await act(async () => refresh.click())
  await settle()
  expect(cards()).toContain('methods:trial')
})

it('never shows a verified link against a different active revision', async () => {
  vi.mocked(api.graph).mockResolvedValue({ ...graph, nodes: graph.nodes.map(n => ({ ...n, commit: pin })) })
  await mount()
  await toggle()
  expect(host.textContent).toContain('Repository changed')
  expect(cards()).toEqual(['root', 'trial'])
  expect(host.querySelector('.canvas-ref')).toBeNull()
})

it('skips the canvas request for a single configured repository', async () => {
  vi.mocked(api.repositories).mockResolvedValue(['lab'])
  await mount()
  expect(api.canvas).not.toHaveBeenCalled()
  expect(host.querySelector('.canvas-picker')).toBeNull()
})

it('adds graphs in click order, keeps the menu open and removes only the unchecked graph', async () => {
  vi.mocked(api.repositories).mockResolvedValue(['lab', 'methods', 'data', 'hidden'])
  vi.mocked(api.canvas).mockImplementation(async aliases => ({
    repositories: aliases.map(alias => ({ alias, graph })), links: [],
  }))
  await mount()
  await toggle(2)
  expect(cards()).toContain('data:trial')
  await act(async () => choices()[1].click())
  expect(cards()).toContain('data:trial')
  await settle()
  expect(api.canvas).toHaveBeenLastCalledWith(['lab', 'data', 'methods'], expect.any(AbortSignal))
  expect(cards()).toContain('data:trial')
  expect(cards()).toContain('methods:trial')
  expect(trigger().textContent).toContain('+2')
  expect(menu().hidden).toBe(false)
  await toggle(2)
  expect(cards()).not.toContain('data:trial')
  expect(cards()).toContain('methods:trial')
  expect(cards()).not.toContain('hidden:trial')
  await act(async () => choices()[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })))
  expect(menu().hidden).toBe(true)
  expect(document.activeElement).toBe(trigger())
  await act(async () => trigger().click())
  await act(async () => document.body.dispatchEvent(new Event('pointerdown', { bubbles: true })))
  expect(menu().hidden).toBe(true)
})

it('remembers checked aliases in the tab and starts fresh without tab storage', async () => {
  await mount()
  await toggle()
  for (const fresh of [false, true]) {
    await act(async () => root.unmount())
    if (fresh) sessionStorage.clear()
    root = createRoot(host)
    vi.mocked(api.canvas).mockClear()
    await mount()
    expect(choices()[1].checked).toBe(!fresh)
    expect(api.canvas).toHaveBeenCalledTimes(fresh ? 0 : 1)
  }
})

it('keeps the selected experiment and its file panel mounted when repositories change', async () => {
  vi.spyOn(api, 'files').mockResolvedValue({ commit: head, files: [{ path: 'notes.txt', kind: 'file', size: 4 }] })
  vi.spyOn(api, 'file').mockResolvedValue({ commit: head, path: 'notes.txt', content: 'test' })
  await mount()
  const trial = [...host.querySelectorAll('button')].find(btn => btn.textContent === 'trial')!
  await act(async () => trial.click())
  const panel = host.querySelector('.app__side')
  expect(panel).toBeTruthy()
  await act(async () => host.querySelector<HTMLButtonElement>('.files-toggle')!.click())
  await act(async () => host.querySelector<HTMLButtonElement>('.quick-look')!.click())
  const preview = host.querySelector('.file-preview')
  expect(preview?.textContent).toBe('test')
  vi.mocked(api.files).mockClear()
  await toggle()
  expect(host.querySelector('.app__side')).toBe(panel)
  await toggle()
  expect(host.querySelector('.app__side')).toBe(panel)
  expect(host.querySelector('.file-preview')).toBe(preview)
  expect(api.files).not.toHaveBeenCalled()
})

it('retries a busy snapshot while keeping the latest selection', async () => {
  vi.mocked(api.canvas).mockRejectedValueOnce(new ApiClientError(429, { code: 'busy', message: 'Busy' }))
  await mount()
  await toggle()
  await act(async () => { await vi.advanceTimersByTimeAsync(300) })
  expect(api.canvas).toHaveBeenCalledTimes(2)
  expect(cards()).toContain('methods:trial')
})
