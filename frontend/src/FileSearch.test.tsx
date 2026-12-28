// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import App from './App'
import { api, ApiClientError } from './api'
import { parseSearch, SEARCH_DELAY } from './search'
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
async function typeQuery(value: string) {
  const input = div.querySelector<HTMLInputElement>('.explorer-search input')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}
const tick = async (ms = SEARCH_DELAY) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
async function submit() {
  await shortcut()
  await typeQuery('narrative state')
  await tick()
}

beforeEach(() => {
  vi.useFakeTimers()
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
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  history.replaceState(null, '', '/')
  Object.assign(route, { experiment: undefined, commit: null })
})

it('searches, highlights graph nodes and opens the exact source line at a historical commit', async () => {
  await act(async () => root.render(<App />))
  await submit()
  expect(api.searchFiles).toHaveBeenCalledWith('narrative state', ['alpha'], expect.anything())
  expect(div.querySelector('.search-dropdown mark')?.textContent).toBe(hit.match)
  expect(div.querySelector('.search-dropdown a')?.getAttribute('href')).toBe(url)
  await click('.search-summary button')
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('alpha')
  await shortcut()
  await click('.search-dropdown a')
  await settleFeatures(div)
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
  await settleFeatures(div)
  expect(div.querySelector('.reader-code mark')?.textContent).toContain(hit.match)
  const copy = [...div.querySelectorAll('button')].find(b => b.textContent === 'Copy line 2 link')!
  await act(async () => copy.click())
  expect(writeText).toHaveBeenCalledWith(location.origin + url)
  await click('.reader-back')
  expect(location.search).toBe('?commit=' + commit)
})

it('validates full experiment pins once without walking history or listing files', async () => {
  Object.assign(route, { experiment: 'alpha', commit })
  await act(async () => root.render(<App />))
  expect(api.file).toHaveBeenCalledTimes(1)
  expect(api.file).toHaveBeenCalledWith('alpha', 'experiment.json', commit, expect.any(AbortSignal))
  expect(api.commits).not.toHaveBeenCalled()
  expect(api.files).not.toHaveBeenCalled()
  expect(div.querySelector('.badge--pinned')?.textContent).toContain(commit.slice(0, 12))
})

it('rejects a mismatched linked manifest before selecting a revision', async () => {
  Object.assign(route, { experiment: 'alpha', commit })
  vi.mocked(api.file).mockResolvedValueOnce({ path: 'experiment.json', commit: head, content: JSON.stringify(manifest) })
  await act(async () => root.render(<App />))
  expect(div.textContent).toContain('Unexpected experiment revision')
  expect(div.querySelector('.inspector')).toBeNull()
  expect(api.commits).not.toHaveBeenCalled()
})

it('still resolves short experiment links against history', async () => {
  Object.assign(route, { experiment: 'alpha', commit: commit.slice(0, 8) })
  await act(async () => root.render(<App />))
  expect(api.commits).toHaveBeenCalledTimes(1)
  expect(api.file).toHaveBeenCalledWith('alpha', 'experiment.json', commit, expect.any(AbortSignal))
  expect(api.files).not.toHaveBeenCalled()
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

it('discards a late response when the search is cleared', async () => {
  let finish!: (value: typeof results) => void
  vi.mocked(api.searchFiles).mockReturnValue(new Promise(resolve => { finish = resolve }))
  await act(async () => root.render(<App />))
  await submit()
  await click('[aria-label="Clear search"]')
  await act(async () => finish(results))
  await shortcut()
  expect(div.querySelector('.search-dropdown a')).toBeNull()
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('')
})

it('returns to the cited line when the same result is reopened from another reader tab', async () => {
  vi.mocked(api.files).mockImplementation(async (_, pin) => ({
    commit: pin!, files: [path, 'other.md'].map(name => ({ path: name, size: 40, kind: 'file' })),
  }))
  await act(async () => root.render(<App />))
  await submit()
  await click('.search-dropdown a')
  await settleFeatures(div)
  await click('.reader-tree [title="other.md"]')
  expect(location.search).toContain('file=other.md')
  await shortcut()
  await click('.search-dropdown a')
  await settleFeatures(div)
  expect(location.pathname + location.search).toBe(url)
  expect(div.querySelector('.reader-page:not([hidden]) mark')?.textContent).toContain(hit.match)
})

function twoNodes() {
  vi.mocked(api.graph).mockResolvedValue({
    nodes: [
      { manifest: { ...manifest, status: 'completed', tags: ['story'] }, branch: 'experiments/alpha', commit: head },
      { manifest: { ...manifest, title: 'Narrative state', id: 'beta', status: 'proposed' },
        branch: 'experiments/beta', commit },
    ], edges: [],
  })
}

it('unions instant metadata with debounced file matches in a single field', async () => {
  twoNodes()
  await act(async () => root.render(<App />))
  expect(div.querySelectorAll('input[type=search]')).toHaveLength(1)
  expect(div.textContent).not.toContain('Search files')
  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true }))
  })
  expect(document.activeElement).toBe(div.querySelector('input[type=search]'))
  await typeQuery('narrative')
  await tick(200)
  await typeQuery('narrative state')
  await tick(SEARCH_DELAY - 1)
  expect(api.searchFiles).not.toHaveBeenCalled()
  expect(div.querySelector('[data-result=experiment]')?.textContent).toContain('beta')
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('beta')
  await tick(1)
  expect(api.searchFiles).toHaveBeenCalledTimes(1)
  expect(div.querySelector('[data-result=file]')?.textContent).toContain('alpha')
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('beta,alpha')
  await click('[data-result=experiment]')
  expect(div.querySelector('.inspector h2')?.textContent).toBe('Narrative state')
  expect(div.querySelector('.search-dropdown')).toBeNull()
})

it('applies graph filters and query filters before scanning and skips metadata-only scans', async () => {
  twoNodes()
  await act(async () => root.render(<App />))
  await shortcut()
  await typeQuery('type:experiment alpha')
  await tick()
  expect(div.querySelector('[data-result=experiment]')?.textContent).toContain('Alpha')
  expect(api.searchFiles).not.toHaveBeenCalled()
  await typeQuery('type:file tag:story "narrative state"')
  await tick()
  expect(api.searchFiles).toHaveBeenCalledWith('"narrative state"', ['alpha'], expect.anything())
  expect(div.querySelector('[data-result=experiment]')).toBeNull()
  await typeQuery('status:completed file:*.md alpha')
  await tick()
  expect(api.searchFiles).toHaveBeenLastCalledWith('status:completed file:*.md alpha', ['alpha'], expect.anything())
  expect(div.querySelector('[data-result=experiment]')).toBeNull()
  await click('.progress-strip button:has([data-status=proposed])')
  await tick()
  expect(api.searchFiles).toHaveBeenCalledTimes(2)
  expect(div.querySelector('[data-matches]')?.getAttribute('data-matches')).toBe('')
  await typeQuery('alpha')
  await tick()
  expect(api.searchFiles).toHaveBeenLastCalledWith('alpha', ['beta'], expect.anything())
})

it('deduplicates nodes and prevents stale results after a query change', async () => {
  let finish!: (value: typeof results) => void
  vi.mocked(api.searchFiles).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  await act(async () => root.render(<App />))
  await submit()
  const signal = vi.mocked(api.searchFiles).mock.calls[0][2]
  await typeQuery('alpha')
  expect(signal.aborted).toBe(true)
  await act(async () => finish(results))
  expect(div.querySelector('[data-result=file]')).toBeNull()
  await tick()
  expect(div.querySelector('.search-summary')?.textContent).toContain('1 experiment')
  expect(div.querySelectorAll('[data-result]')).toHaveLength(2)
})

it('keeps metadata accessible when Git is busy or fails and supports retry', async () => {
  vi.mocked(api.searchFiles)
    .mockRejectedValueOnce(new ApiClientError(429, { code: 'busy', message: 'Busy' }))
    .mockRejectedValueOnce(new Error('Scan failed'))
    .mockResolvedValueOnce({ ...results, incomplete: true, total: 160 })
  await act(async () => root.render(<App />))
  await shortcut()
  await typeQuery('alpha')
  await tick()
  await tick()
  expect(div.querySelector('[data-result=experiment]')).toBeTruthy()
  expect(div.querySelector('[role=alert]')?.textContent).toContain('Scan failed')
  await click('[role=alert] button')
  await tick()
  expect(div.querySelector('.search-dropdown')?.textContent).toContain('Partial search')
  expect(div.querySelector('.search-dropdown')?.textContent).toContain('1 of 160')
})

it('navigates results with the keyboard and dismisses search without closing the reader', async () => {
  await act(async () => root.render(<App />))
  await submit()
  const key = async (value: string) => act(async () => {
    document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: value, bubbles: true }))
  })
  await key('ArrowDown')
  expect(document.activeElement).toBe(div.querySelector('[data-result=file]'))
  await key('ArrowUp')
  await key('Enter')
  await settleFeatures(div)
  expect(div.querySelector('.reader')).toBeTruthy()
  await shortcut()
  expect(div.querySelector('.reader-search[open]')).toBeTruthy()
  await key('Escape')
  expect(div.querySelector('.reader-search')).toBeNull()
  expect(div.querySelector('.reader')).toBeTruthy()
})

it('parses quoted terms and rejects ambiguous scopes', () => {
  expect(parseSearch('tag:"long tag" file:"notes/*.md" "working  memory"')).toMatchObject({
    phrase: 'working  memory', tag: 'long tag', filesOnly: true,
    fileQuery: 'file:"notes/*.md" "working  memory"',
  })
  for (const query of ['type:bad hi', 'type:experiment file:*.md x', 'tag:a tag:b', 'status:no x', '"open']) {
    expect(parseSearch(query).error).toBeTruthy()
  }
})
