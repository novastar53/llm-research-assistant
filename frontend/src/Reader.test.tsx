// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { deferred } from './deferred'
import { settleFeatures } from './settleFeatures'
import { api } from './api'
import { FilePanel } from './FilePanel'
import { Reader } from './Reader'
import { figureResolver } from './ReaderContent'
import { renderMarkdown } from './markdown'
import type { FileListing } from './types'

const commit = 'b'.repeat(40)
const listing: FileListing = {
  commit, files: [
    ...['experiment.md', 'run.py', 'plot 1.png', 'notes/summary.md'].map(path => ({
      path, size: 32, kind: 'file' as const,
    })),
    { path: 'link.png', size: 0, kind: 'symlink' },
  ],
}
const session = { experimentId: 'baseline', repository: 'lab', listing, path: 'experiment.md' }
const python = 'def run():\n    return "<script>" # hello\n'
let div: HTMLDivElement
let root: ReturnType<typeof createRoot>
const button = (selector: string) => div.querySelector<HTMLButtonElement>(selector)!
const click = async (selector: string) => act(async () => button(selector).click())

beforeEach(() => {
  // jsdom does not implement native modal dialogs.
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  div = document.createElement('div')
  document.body.appendChild(div)
  root = createRoot(div)
  vi.spyOn(api, 'files').mockResolvedValue(listing)
  vi.spyOn(api, 'file').mockImplementation(async (_, path) => ({
    path, commit, content: path === 'run.py' ? python : '# Results\n\n$x^2$',
  }))
})
afterEach(async () => {
  await act(async () => root.unmount())
  div.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

it('opens the exact listing by default and keeps quick preview separate', async () => {
  const onRead = vi.fn()
  await act(async () => root.render(<FilePanel experimentId="baseline"
    revision={{ kind: 'pinned', commit }} onRead={onRead} />))
  expect(api.files).not.toHaveBeenCalled()
  await click('.files-toggle')
  await click('[title="run.py"]')
  expect(onRead).toHaveBeenCalledWith(listing, 'run.py')
  expect(api.file).not.toHaveBeenCalled()
  await click('[aria-label="Quick preview run.py"]')
  expect(onRead).toHaveBeenCalledTimes(1)
  expect(div.querySelector('.file-preview')?.textContent).toBe(python)
  expect(button('[title="link.png"]').disabled).toBe(true)
})

it('keeps tabs pinned, de-duplicates files and supports shortcuts', async () => {
  const close = vi.fn()
  await act(async () => root.render(<Reader session={session} onClose={close} />))
  await settleFeatures(div)
  expect(div.querySelector('.reader-prose .katex')).toBeTruthy()
  await click('.reader-tree [title="run.py"]')
  await click('.reader-tree [title="run.py"]')
  expect(div.querySelectorAll('.reader-tab')).toHaveLength(2)
  expect(div.querySelector('.reader-code code')?.textContent).toBe(python)
  expect(div.querySelector('.syntax-keyword')?.textContent).toBe('def')
  expect(div.querySelector('script')).toBeNull()
  expect(api.file).toHaveBeenLastCalledWith('baseline', 'run.py', commit, expect.anything())
  await click('[aria-label="Increase text size"]')
  expect(localStorage.getItem('reader-font-size')).toBe('19')
  await click('[aria-label="Close run.py"]')
  expect(div.querySelector('.reader-tab.is-current')?.textContent).toContain('experiment.md')
  const key = (key: string) => act(async () => {
    div.querySelector('dialog')!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }))
  })
  await key('f')
  expect(div.querySelector('.reader-tree')).toBeNull()
  await key('Escape')
  expect(close).toHaveBeenCalledOnce()
})

it('resolves only committed relative raster images within the same tree', () => {
  const resolve = figureResolver({ ...session, path: 'notes/summary.md' })
  for (const path of ['https://outside/plot.png', '//outside', '../link.png', 'bad.svg',
    '../../plot 1.png', '%2Fplot%201.png', 'data:image/png;base64,AAAA', '%XX', '../missing.png']) {
    expect(resolve(path)).toBeUndefined()
  }
  const html = renderMarkdown('![figure](../plot%201.png) ![remote](https://outside/plot.png)', resolve)
  div.innerHTML = html
  expect(div.querySelectorAll('img')).toHaveLength(1)
  expect(div.querySelector('img')?.getAttribute('src')).toBe(api.rawFileUrl('baseline', 'plot 1.png', commit))
  expect(html).not.toContain('outside')
})

it('never renders a different revision under the selected commit', async () => {
  vi.mocked(api.file).mockResolvedValue({ path: session.path, commit: 'a'.repeat(40), content: 'wrong' })
  await act(async () => root.render(<Reader session={session} onClose={vi.fn()} />))
  expect(div.querySelector('[role="alert"]')?.textContent).toContain('Unexpected file revision')
  expect(div.textContent).not.toContain('wrong')
})

it('keeps shortcuts working when fullscreen removes the focused tab', async () => {
  await act(async () => root.render(<Reader session={session} onClose={vi.fn()} />))
  button('.reader-tab button').focus()
  const toggle = () => act(async () => {
    document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'f', bubbles: true }))
  })
  await toggle()
  expect(div.querySelector('.reader-tabs')).toBeNull()
  await toggle()
  expect(div.querySelector('.reader-tabs')).not.toBeNull()
})

it('aborts a collapsed listing and ignores a late response after reopening', async () => {
  let finish!: (value: typeof listing) => void
  vi.mocked(api.files).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  await act(async () => root.render(<FilePanel experimentId="baseline" revision={{ kind: 'pinned', commit }} />))
  await click('.files-toggle')
  const signal = vi.mocked(api.files).mock.calls[0][2]!
  expect(div.textContent).toContain('Loading files')
  await click('.files-toggle')
  expect(signal.aborted).toBe(true)
  expect(div.querySelector('.file-tree')).toBeNull()
  await click('.files-toggle')
  await act(async () => finish({ ...listing, files: [] }))
  expect(api.files).toHaveBeenCalledTimes(2)
  expect(button('[title="run.py"]')).toBeTruthy()
})

it('keeps the graph accessible and lets users dismiss a failed module download', async () => {
  const load = vi.fn().mockRejectedValue(new Error('missing asset'))
  const Panel = deferred<{ onClose: () => void }>('panel', load)
  const close = vi.fn()
  expect(load).not.toHaveBeenCalled()
  await act(async () => root.render(<><main>Graph</main><Panel onClose={close} /></>))
  expect(div.querySelector('main')?.textContent).toBe('Graph')
  expect(div.querySelector('[role=alert]')?.textContent).toContain('Could not load panel')
  await click('[role=alert] button')
  expect(close).toHaveBeenCalledOnce()
})

it('does not replay a dismissed Copilot preview when reopening Files', async () => {
  const panel = (nonce: number) => <FilePanel experimentId="baseline" revision={{ kind: 'pinned', commit }}
    requestedFile={{ path: 'run.py', commit, nonce }} />
  await act(async () => root.render(panel(1)))
  expect(div.querySelector('.file-preview')?.textContent).toBe(python)
  await click('.files-toggle')
  await click('.files-toggle')
  expect(api.files).toHaveBeenCalledTimes(2)
  expect(api.file).toHaveBeenCalledTimes(1)
  expect(div.querySelector('.file-preview')).toBeNull()
  await click('.files-toggle')
  await act(async () => root.render(panel(2)))
  expect(api.file).toHaveBeenCalledTimes(2)
  expect(div.querySelector('.file-preview')?.textContent).toBe(python)
})

it('rejects quick preview content from the wrong path or commit', async () => {
  await act(async () => root.render(<FilePanel experimentId="baseline"
    revision={{ kind: 'pinned', commit }} onRead={vi.fn()} />))
  await click('.files-toggle')
  for (const wrong of [{ commit, path: 'wrong.py' }, { commit: 'a'.repeat(40), path: 'run.py' }]) {
    vi.mocked(api.file).mockResolvedValueOnce({ ...wrong, content: 'wrong content' })
    await click('[aria-label="Quick preview run.py"]')
    expect(div.querySelector('.file-preview')).toBeNull()
    expect(div.textContent).toContain('Unexpected file revision.')
  }
})

it('skips image indexing until Markdown actually references a figure', () => {
  const files = vi.fn(() => listing.files)
  const resolve = figureResolver({ ...session, listing: { commit, get files() { return files() } } })
  expect(files).not.toHaveBeenCalled()
  expect(resolve('https://outside.example/x.png')).toBeUndefined()
  expect(files).not.toHaveBeenCalled()
  expect(resolve('plot%201.png')).toBeTruthy()
  expect(resolve('plot%201.png')).toBeTruthy()
  expect(files).toHaveBeenCalledTimes(1)
})
