// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import App from './App'
import { api } from './api'
import { loadTarget } from './FileSearch'
import { fileLink, parseFileTarget, route } from './workspace'

vi.mock('./GraphPane', () => ({
  GraphPane: ({ searchMatches }: { searchMatches: Set<string> }) =>
    <div data-matches={[...searchMatches].join(',')} />,
}))

const head = 'a'.repeat(40)
const commit = 'b'.repeat(40)
const path = 'docs/A & B + #1.md'
const manifest = { id: 'alpha', title: 'Alpha', description: '', parents: [] }
const url = fileLink('alpha', commit, path, 2)
const hit = { experiment_id: 'alpha', commit, path, line: 2, url,
  before: '', match: 'Narrative state', after: ' <script>' }
const results = { hits: [hit], total: 1, experiments: ['alpha'], incomplete: false }
const scroll = vi.fn()
let div: HTMLDivElement
let root: ReturnType<typeof createRoot>
const click = async (selector: string) => act(async () => div.querySelector<HTMLElement>(selector)!.click())
const shortcut = async () => act(async () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true }))
})
async function submit() {
  await shortcut()
  const input = div.querySelector<HTMLInputElement>('.file-search input')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'narrative state')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('.file-search form button')
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  HTMLElement.prototype.scrollIntoView = scroll
  div = document.createElement('div')
  document.body.appendChild(div)
  root = createRoot(div)
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'graph').mockResolvedValue({
    nodes: [{ manifest, branch: 'experiments/alpha', commit: head }], edges: [],
  })
  vi.spyOn(api, 'share').mockResolvedValue({})
  vi.spyOn(api, 'commits').mockResolvedValue([head, commit].map(commit => ({
    commit, subject: 'Update', committed_at: '2026-12-27T12:00:00Z',
  })))
  vi.spyOn(api, 'searchFiles').mockResolvedValue(results)
  vi.spyOn(api, 'files').mockImplementation(async (_, pin) => ({
    commit: pin!, files: [{ path, size: 40, kind: 'file' }],
  }))
  vi.spyOn(api, 'file').mockImplementation(async (_, name, pin) => ({
    commit: pin!, path: name,
    content: name === path ? '# Title\nNarrative state <script>\nend' : JSON.stringify(manifest),
  }))
})

afterEach(async () => {
  await act(async () => root.unmount())
  div.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  history.replaceState(null, '', '/')
  Object.assign(route, { experiment: undefined, commit: null })
})

it('searches, highlights graph nodes and opens the exact source line at a historical commit', async () => {
  await act(async () => root.render(<App />))
  await submit()
  expect(api.searchFiles).toHaveBeenCalledWith('narrative state', expect.anything())
  expect(div.querySelector('.file-search mark')?.textContent).toBe(hit.match)
  expect(div.querySelector('.file-search a')?.getAttribute('href')).toBe(url)
  await click('.file-search-summary button')
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('alpha')
  await shortcut()
  await click('.file-search a')
  expect(api.file).toHaveBeenCalledWith('alpha', path, commit, expect.anything())
  expect(div.querySelector('.reader-code mark')?.textContent).toBe('Narrative state <script>')
  expect(scroll).toHaveBeenCalledWith({ block: 'center', inline: 'nearest' })
  expect(div.querySelector('script')).toBeNull()
  expect(location.pathname + location.search).toBe(url)
  await click('.reader-back')
  expect(div.querySelector('.reader')).toBeNull()
  expect(location.search).toBe('')
})

it('opens a pasted URL and copies the same pin, including escaped path and line', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  Object.assign(route, { experiment: 'alpha', commit })
  history.replaceState(null, '', url)
  await act(async () => root.render(<App />))
  expect(div.querySelector('.reader-code mark')?.textContent).toContain(hit.match)
  const copy = [...div.querySelectorAll('button')].find(b => b.textContent === 'Copy line 2 link')!
  await act(async () => copy.click())
  expect(writeText).toHaveBeenCalledWith(location.origin + url)
  await click('.reader-back')
  expect(location.search).toBe('?commit=' + commit)
})

it('rejects ambiguous URLs and mismatched responses without opening HEAD', async () => {
  const parse = (s: string) => parseFileTarget(new URL(s, location.origin))
  expect(parse(url)?.path).toBe(path)
  for (const invalid of [url + '&file=x', url + '&line=1', url.replace('line=2', 'line=0'),
    url.replace(commit, 'HEAD'), url.replace('commit=' + commit, '')]) {
    expect(() => parse(invalid)).toThrow()
  }
  vi.mocked(api.files).mockResolvedValueOnce({ commit: head, files: [] })
  await expect(loadTarget(hit)).rejects.toThrow('unavailable')
  expect(api.file).not.toHaveBeenCalled()
})

it('discards a late response when the search dialog closes', async () => {
  let finish!: (value: typeof results) => void
  vi.mocked(api.searchFiles).mockReturnValue(new Promise(resolve => { finish = resolve }))
  await act(async () => root.render(<App />))
  await submit()
  await click('.file-search button[type=button]')
  await act(async () => finish(results))
  await shortcut()
  expect(div.querySelector('.file-search a')).toBeNull()
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('')
})

it('returns to the cited line when the same result is reopened from another reader tab', async () => {
  vi.mocked(api.files).mockImplementation(async (_, pin) => ({
    commit: pin!, files: [path, 'other.md'].map(name => ({ path: name, size: 40, kind: 'file' })),
  }))
  await act(async () => root.render(<App />))
  await submit()
  await click('.file-search a')
  await click('.reader-tree [title="other.md"]')
  expect(location.search).toContain('file=other.md')
  await shortcut()
  await click('.file-search a')
  expect(location.pathname + location.search).toBe(url)
  expect(div.querySelector('.reader-page:not([hidden]) mark')?.textContent).toContain(hit.match)
})
