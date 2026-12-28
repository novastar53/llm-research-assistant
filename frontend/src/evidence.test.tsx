// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { settleFeatures } from './settleFeatures'
import App from './App'
import { api, ApiClientError } from './api'
import { route, sessionKey } from './workspace'
import { capture } from './evidence'
import { renderMarkdown } from './markdown'

vi.mock('./GraphPane', () => ({
  GraphPane: ({ onSelect }: { onSelect: (id: string) => void }) =>
    <button className="select-trial" onClick={() => onSelect('trial')}>Select</button>,
}))

const id = 'trial'
const head = 'b'.repeat(40)
const commit = 'a'.repeat(40)
const target = { id, commit }
const code = '# 🌎\ndef foo():\n    return 13\n'
const markdown = 'Repeated phrase\r\n\r\nRepeated **phrase**.\r\n\r\nNext paragraph'
const manifest = { id, title: 'Trial', parents: [], description: '' }
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
const sources = new Map([
  ['train.py', code], ['blog.md', markdown], ['curve.png', ''],
  ['plot.md', '![figure](curve.png)'],
  ['sample.csv', 'name,loss\nfirst,2\nsecond,1\n'],
  ['record.tsv', 'name\n' + Array.from({ length: 55 }, (_, i) => 'row ' + i).join('\n')],
  ['results.json', '[{"a/b~":9007199254740993},{"loss":1.2300}]'],
  ['saved.ipynb', JSON.stringify({ nbformat: 4, cells: [
    { cell_type: 'markdown', source: '![figure](curve.png)' },
    { cell_type: 'code', outputs: [{ text: 'a' }, { data: { 'image/png': png } }] },
  ] })],
])
let host: HTMLElement
let root: ReturnType<typeof createRoot>
async function click(selector: string) {
  await act(async () => host.querySelector<HTMLElement>(selector)!.click())
  await settleFeatures(host)
}

function range(from: Node, start: number, to: Node, end: number) {
  const r = document.createRange()
  r.setStart(from, start)
  r.setEnd(to, end)
  return r
}

function highlight(r: Range, event = 'pointerup') {
  return act(async () => {
    const selection = document.getSelection()!
    selection.removeAllRanges()
    selection.addRange(r)
    document.dispatchEvent(new Event(event))
  })
}

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'repositories').mockResolvedValue([])
  vi.spyOn(api, 'graph').mockResolvedValue({
    nodes: [{ manifest, branch: 'experiments/trial', commit: head }], edges: [],
  })
  vi.spyOn(api, 'commits').mockResolvedValue([head, commit].map(commit => ({
    commit, subject: 'example', committed_at: '2026-12-26T00:00:00Z',
  })))
  vi.spyOn(api, 'files').mockImplementation(async (_, pin) => ({
    commit: pin!, files: [...sources.keys()].map(path => ({ path, size: 24, kind: 'file' })),
  }))
  vi.spyOn(api, 'file').mockImplementation(async (_, path, pin) => ({
    commit: pin!, path, content: sources.get(path) ?? JSON.stringify(manifest),
  }))
  vi.spyOn(api, 'share').mockResolvedValue({})
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
  await act(async () => root.render(<App />))
  await click('.select-trial')
  await click('.commit-picker button')
  await act(async () => {
    const select = host.querySelector<HTMLSelectElement>('.commit-picker select')!
    select.value = commit
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await click('.files-toggle')
})

afterEach(async () => {
  await act(async () => root.unmount())
  document.getSelection()?.removeAllRanges()
  host.remove()
  route.alias = ''
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it('shares a pinned source range across tokens without the gutter or text payload', async () => {
  await click('.file-panel [title="train.py"]')
  const keywords = host.querySelectorAll('.reader-code .syntax-keyword')
  const r = range(keywords[0].firstChild!, 1, keywords[1].firstChild!, 3)
  await highlight(r)
  const excerpt = { ...target, path: 'train.py', start: code.indexOf('ef'), end: code.indexOf('urn') }
  expect(api.share).toHaveBeenLastCalledWith([target], excerpt)
  expect(host.querySelector('dialog .agent-evidence')?.textContent).toContain('Lines 2–3')
  vi.spyOn(document, 'hasFocus').mockReturnValue(false)
  await act(async () => window.dispatchEvent(new Event('blur')))
  expect(api.share).toHaveBeenLastCalledWith([target], excerpt)
  vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  await click('[aria-label="Clear text selection"]')
  expect(api.share).toHaveBeenLastCalledWith([target])
  expect(document.getSelection()?.rangeCount).toBe(0)
  expect(host.querySelector('.agent-evidence')).toBeNull()
})

it('maps the right occurrence of rendered Markdown and clears it on tab changes', async () => {
  await click('.file-panel [title="blog.md"]')
  const text = host.querySelector('.reader-prose strong')!.firstChild!
  await highlight(range(text, 0, text, 6), 'keyup')
  const start = markdown.lastIndexOf('phrase')
  expect(api.share).toHaveBeenLastCalledWith([target], { ...target, path: 'blog.md', start, end: start + 6 })
  expect(host.querySelector('.agent-evidence')?.textContent).toContain('Line 3')
  await click('.reader-tree [title="train.py"]')
  expect(api.share).toHaveBeenLastCalledWith([target])
  expect(host.querySelector('.agent-evidence')).toBeNull()
  await click('.reader-tab [title="blog.md"]')
  expect(host.querySelector('.agent-evidence')).toBeNull()
})

it('shares visible quick previews and clears stale evidence on revision changes', async () => {
  await click('[aria-label="Quick preview blog.md"]')
  const first = host.querySelector('.markdown-preview p')!.firstChild!
  const last = host.querySelector('.markdown-preview p:last-child')!.firstChild!
  await highlight(range(first, 0, last, 4))
  expect(api.share).toHaveBeenLastCalledWith([target], {
    ...target, path: 'blog.md', start: 0, end: markdown.indexOf('Next') + 4,
  })
  await act(async () => {
    const select = host.querySelector<HTMLSelectElement>('.commit-picker select')!
    select.value = ''
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  expect(api.share).toHaveBeenLastCalledWith([{ id, commit: head }])
  expect(host.querySelector('.agent-evidence')).toBeNull()
})

it('debounces selection changes, ignores other UI, and removes rejected text', async () => {
  await click('[aria-label="Quick preview train.py"]')
  const text = host.querySelector('.file-preview')!.firstChild!
  vi.useFakeTimers()
  await highlight(range(text, 0, text, 4), 'selectionchange')
  await highlight(range(text, 0, text, 5), 'selectionchange')
  expect(api.share).toHaveBeenLastCalledWith([target])
  await act(async () => vi.advanceTimersByTimeAsync(110))
  expect(api.share).toHaveBeenLastCalledWith([target], { ...target, path: 'train.py', start: 0, end: 5 })
  vi.mocked(api.share).mockRejectedValueOnce(new ApiClientError(400, { code: 'invalid_argument', message: 'blocked' }))
  await highlight(range(text, 0, text, 6))
  expect(host.querySelector('.agent-evidence')?.textContent).toContain('Text not shared')
  expect(api.share).toHaveBeenLastCalledWith([target])
  const outside = host.querySelector('h1')!
  await highlight(range(outside, 0, outside, 1))
  expect(host.querySelector('.agent-evidence')).toBeNull()
})

it('refuses ambiguous rendered text, oversized spans and selections crossing outside a file', () => {
  const block = document.createElement('article')
  const file = { ...target, path: 'blog.md' }
  const source = '[x](x)'
  block.innerHTML = renderMarkdown(source, undefined, true)
  const link = block.querySelector('a')!.firstChild!
  expect(capture(block, range(link, 0, link, 1), source, file, true)?.label).toContain('Source')
  block.textContent = 'a'.repeat(16_385)
  expect(capture(block, range(block, 0, block, 1), block.textContent, file, false)?.excerpt).toBeUndefined()
  const parent = document.createElement('div')
  parent.append(block, 'outside')
  expect(capture(block, range(block, 0, parent, 2), block.textContent, file, false)).toBeNull()
})

const open = (path: string) => click('.file-panel [title="' + path + '"]')
const selection = (path: string, selector: object) => {
  expect(api.share).toHaveBeenLastCalledWith([target], { ...target, path, ...selector })
  expect(host.querySelector('.agent-evidence')?.textContent).toContain(path)
}

it('uses the original CSV record after sorting and respects header mode', async () => {
  await open('sample.csv')
  await click('[title="Sort by loss"]')
  await click('tbody td')
  selection('sample.csv', { type: 'row', record: 3, header: true })
  expect(host.querySelector('tbody [aria-pressed="true"]')?.textContent).toBe('2')
  await click('[title="Sort by loss"]')
  expect(host.querySelector('tbody tr:last-child [aria-pressed=true]')).toBeTruthy()
  await click('.grid-tools input[type=checkbox]')
  expect(api.share).toHaveBeenLastCalledWith([target])
  await click('tbody button')
  selection('sample.csv', { type: 'row', record: 1, header: false })
  await click('.result-toolbar button:last-child')
  expect(api.share).toHaveBeenLastCalledWith([target])
})

it('keeps TSV record identities through paging and filtering', async () => {
  await open('record.tsv')
  await click('.grid-pagination button:last-child')
  await click('tbody td')
  selection('record.tsv', { type: 'row', record: 52, header: true })
  await act(async () => {
    const input = host.querySelector<HTMLInputElement>('[aria-label="Filter rows"]')!
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'row 23')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(api.share).toHaveBeenLastCalledWith([target])
  await click('tbody td')
  selection('record.tsv', { type: 'row', record: 25, header: true })
})

it('selects escaped JSON pointers in both views and skips missing fields', async () => {
  await open('results.json')
  expect(host.querySelectorAll('tbody .json-cell')).toHaveLength(2)
  await click('tbody .json-cell')
  selection('results.json', { type: 'json', pointer: '/0/a~1b~0' })
  expect(host.querySelector('.json-cell[aria-pressed=true]')?.textContent).toBe('9007199254740993')
  await click('.result-toolbar button:nth-child(2)')
  expect(api.share).toHaveBeenLastCalledWith([target])
  await click('.json-children .json-branch')
  await click('.json-leaf')
  selection('results.json', { type: 'json', pointer: '/0/a~1b~0' })
  await click('.json-children .json-branch')
  expect(api.share).toHaveBeenLastCalledWith([target])
})

it('selects a committed raster from quick preview, reader or Markdown at the same pin', async () => {
  await click('[aria-label="Quick preview curve.png"]')
  await click('.image-preview img')
  selection('curve.png', { type: 'image' })
  await open('curve.png')
  expect(api.share).toHaveBeenLastCalledWith([target])
  await click('.reader-canvas img')
  selection('curve.png', { type: 'image' })
  await click('.reader-tree [title="plot.md"]')
  expect(api.share).toHaveBeenLastCalledWith([target])
  await click('.reader-prose img')
  selection('curve.png', { type: 'image' })
  await click('[aria-label="Clear result selection"]')
  expect(api.share).toHaveBeenLastCalledWith([target])
})

it('keeps image references distinct from inline plot positions in a notebook', async () => {
  await open('saved.ipynb')
  await act(async () => host.querySelector('.reader-prose img')!
    .dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })))
  selection('curve.png', { type: 'image' })
  await click('.saved-plot img')
  const plot = { type: 'plot', cell: 1, output: 1, mime: 'image/png' }
  selection('saved.ipynb', plot)
  expect(host.querySelector('.agent-evidence')?.textContent).toContain('Cell 2 · Output 2')
  await click('.saved-plot button')
  await click('[aria-label="Clear result selection"]')
  await click('.reader-canvas img')
  selection('saved.ipynb', plot)
  await click('.reader-back')
  expect(api.share).toHaveBeenLastCalledWith([target])
})

it('does not treat a pointer drag on the image canvas as a selection', async () => {
  await open('curve.png')
  const canvas = host.querySelector<HTMLElement>('.reader-canvas')!
  canvas.setPointerCapture = vi.fn()
  canvas.scrollTo = vi.fn()
  await act(async () => {
    canvas.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, clientX: 60 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 20 }))
    canvas.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 1 }))
  })
  expect(canvas.scrollTo).toHaveBeenCalled()
  expect(api.share).toHaveBeenLastCalledWith([target])
  await act(async () => canvas.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true })))
  selection('curve.png', { type: 'image' })
})

it('pins mixed evidence across files and commits and reopens the original source line', async () => {
  await click('[aria-label="Quick preview train.py"]')
  const text = host.querySelector('.file-preview')!.firstChild!
  const start = code.indexOf('return')
  await highlight(range(text, start, text, start + 6))
  const first = { ...target, path: 'train.py', start, end: start + 6 }
  await click('.pin-evidence')
  expect(api.share).toHaveBeenLastCalledWith([target], first, [first])
  expect(host.querySelector<HTMLButtonElement>('.pin-evidence')!.disabled).toBe(true)
  await click('[aria-label="Clear text selection"]')
  expect(api.share).toHaveBeenLastCalledWith([target], undefined, [first])

  await act(async () => {
    const select = host.querySelector<HTMLSelectElement>('.commit-picker select')!
    select.value = ''
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await click('.files-toggle')
  await open('sample.csv')
  await click('tbody td')
  await click('.pin-evidence')
  const second = { id, commit: head, path: 'sample.csv', type: 'row', header: true, record: 2 }
  expect(api.share).toHaveBeenLastCalledWith([{ id, commit: head }], second, [first, second])
  expect(host.querySelectorAll('dialog .comparison li')).toHaveLength(2)
  await click('.reader-back')
  expect(api.share).toHaveBeenLastCalledWith([{ id, commit: head }], undefined, [first, second])
  await click('.pin-open')
  expect(host.querySelector('.reader-crumbs code')?.getAttribute('title')).toBe(commit)
  expect(host.querySelector('.reader-code mark')?.textContent).toContain('return')
  await click('[aria-label="Remove pin 1"]')
  expect(api.share).toHaveBeenLastCalledWith([target], undefined, [second])
  await click('.comparison-tools button:last-child')
  expect(api.share).toHaveBeenLastCalledWith([target])
  expect(host.querySelector('.comparison')).toBeNull()
})

it('keeps pins when the server rejects a different selection and refuses to pin it', async () => {
  await open('curve.png')
  await click('.reader-canvas img')
  await click('.pin-evidence')
  const image = { ...target, path: 'curve.png', type: 'image' }
  await click('.reader-tree [title="sample.csv"]')
  vi.mocked(api.share).mockRejectedValueOnce(new ApiClientError(400, { code: 'invalid_argument', message: 'blocked' }))
  await click('tbody td')
  expect(api.share).toHaveBeenLastCalledWith([target], undefined, [image])
  expect(host.querySelector<HTMLButtonElement>('.pin-evidence')!.disabled).toBe(true)
  expect(host.querySelector('.agent-evidence')?.textContent).toContain('Result not shared')
  await click('.reader-back')
  vi.mocked(api.files).mockRejectedValueOnce(new Error('disappeared'))
  await click('.pin-open')
  expect(host.querySelector('.comparison [role=alert]')?.textContent).toContain('Cannot open')
  expect(host.querySelector('dialog.reader')).toBeNull()
  expect(host.querySelectorAll('.comparison li')).toHaveLength(1)
})

it('caps the comparison at eight and permits another pin after removing one', async () => {
  await open('record.tsv')
  for (let i = 1; i <= 8; i++) {
    await click('tbody tr:nth-child(' + i + ') td')
    await click('.pin-evidence')
  }
  await click('tbody tr:nth-child(9) td')
  expect(host.querySelector<HTMLButtonElement>('.pin-evidence')!.disabled).toBe(true)
  expect(host.querySelectorAll('.comparison li')).toHaveLength(8)
  await click('[aria-label="Remove pin 3"]')
  await click('.pin-evidence')
  const pins = vi.mocked(api.share).mock.calls.at(-1)![2]!
  expect(pins.map(p => 'record' in p ? p.record : null)).toEqual([2, 3, 5, 6, 7, 8, 9, 10])
})

// The picker and Follow agent switch both mount a fresh App in this tab.
async function visit(alias: string, names = ['alpha', 'beta']) {
  await act(async () => root.unmount())
  document.getSelection()?.removeAllRanges()
  // In production a full page load recomputes sessionKey from the new URL.
  sessionStorage.removeItem(sessionKey)
  route.alias = alias
  vi.mocked(api.repositories).mockResolvedValue(alias ? names : [])
  vi.mocked(api.share).mockClear()
  root = createRoot(host)
  await act(async () => root.render(<App />))
}

it('keeps distinct pins for identical commits and paths across repository switches', async () => {
  const start = code.indexOf('return')
  const coordinates = { id, commit: head, path: 'train.py', start, end: start + 6 }
  const first = { ...coordinates, alias: 'alpha' }
  const second = { ...coordinates, alias: 'beta' }
  async function pin() {
    await click('.select-trial')
    await click('.files-toggle')
    await click('[aria-label="Quick preview train.py"]')
    const text = host.querySelector('.file-preview')!.firstChild!
    await highlight(range(text, start, text, start + 6))
    expect(host.querySelector<HTMLButtonElement>('.pin-evidence')!.disabled).toBe(false)
    await click('.pin-evidence')
  }

  await visit('alpha')
  await pin()
  expect(api.share).toHaveBeenLastCalledWith([{ id, commit: head }], coordinates, [first])
  expect(JSON.stringify(sessionStorage)).not.toContain('return 13')
  await visit('beta')
  expect(api.share).toHaveBeenLastCalledWith([], undefined, [first])
  expect(host.querySelector('.pin-open small')?.textContent).toBe('alpha')
  const link = host.querySelector<HTMLAnchorElement>('a.pin-open')!
  expect(link.getAttribute('href')).toBe('/repos/alpha/experiments/trial?commit=' + head + '&file=train.py&line=3')
  await pin()
  expect(api.share).toHaveBeenLastCalledWith([{ id, commit: head }], coordinates, [first, second])
  expect(host.querySelectorAll('.comparison li')).toHaveLength(2)
  await visit('alpha')
  expect(api.share).toHaveBeenLastCalledWith(expect.any(Array), undefined, [first, second])
  expect(host.querySelector('button.pin-open small')?.textContent).toBe('alpha')
  expect(host.querySelector('a.pin-open small')?.textContent).toBe('beta')
  await click('[aria-label="Remove pin 1"]')
  await visit('beta')
  expect(api.share).toHaveBeenLastCalledWith(expect.any(Array), undefined, [second])
  await click('.comparison-tools button:last-child')
  await visit('alpha')
  expect(host.querySelector('.comparison')).toBeNull()
  expect(api.share).toHaveBeenLastCalledWith(expect.any(Array))
})

it('isolates standalone mode and allows removing pins for unavailable repositories', async () => {
  await visit('alpha')
  await click('.select-trial')
  await click('.files-toggle')
  await open('curve.png')
  await click('.reader-canvas img')
  await click('.pin-evidence')
  await visit('')
  expect(host.querySelector('.comparison')).toBeNull()
  expect(api.share).toHaveBeenLastCalledWith([])
  await visit('beta', ['beta'])
  expect(host.querySelector('.comparison [role=alert]')?.textContent).toContain('unavailable')
  expect(host.querySelector('a.pin-open')).toBeNull()
  expect(host.querySelector<HTMLButtonElement>('button.pin-open')!.disabled).toBe(true)
  await click('[aria-label="Remove pin 1"]')
  expect(host.querySelector('.comparison')).toBeNull()
})

it('retains in-memory pins and warns if the browser refuses storage', async () => {
  await visit('alpha')
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
  await click('.select-trial')
  await click('.files-toggle')
  await open('curve.png')
  await click('.reader-canvas img')
  await click('.pin-evidence')
  expect(host.querySelector('.comparison [role=status]')?.textContent).toContain('Storage unavailable')
  expect(api.share).toHaveBeenLastCalledWith([{ id, commit: head }],
    { id, commit: head, path: 'curve.png', type: 'image' },
    [{ id, alias: 'alpha', commit: head, path: 'curve.png', type: 'image' }])
})
