// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App'
import { api, ApiClientError } from './api'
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
const sources = new Map([['train.py', code], ['blog.md', markdown]])
let host: HTMLElement
let root: ReturnType<typeof createRoot>
const click = (selector: string) => act(async () => host.querySelector<HTMLElement>(selector)!.click())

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
  await act(async () => {
    const select = host.querySelector<HTMLSelectElement>('.commit-picker select')!
    select.value = commit
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
})

afterEach(async () => {
  await act(async () => root.unmount())
  document.getSelection()?.removeAllRanges()
  host.remove()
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
