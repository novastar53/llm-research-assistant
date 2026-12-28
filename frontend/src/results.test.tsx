// @vitest-environment jsdom
import { resultFormat } from './fileFormats'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import { api } from './api'
import { Reader } from './Reader'
import { parseResult } from './results'

const commit = 'c'.repeat(40)
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
let div: HTMLDivElement
let root: ReturnType<typeof createRoot>

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  div = document.createElement('div')
  document.body.appendChild(div)
  root = createRoot(div)
})

afterEach(async () => {
  await act(async () => root.unmount())
  div.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function read(path: string, content: string, line?: number) {
  vi.spyOn(api, 'file').mockResolvedValue({ path, commit, content })
  const files = [path, 'plot.png'].map(name => ({ path: name, kind: 'file' as const, size: 100 }))
  const session = { path, experimentId: 'trial', repository: 'lab', listing: { commit, files }, line }
  await act(async () => root.render(<Reader session={session} onClose={vi.fn()} />))
  await settleFeatures(div)
  expect(api.file).toHaveBeenCalledWith('trial', path, commit, expect.anything(), true)
}

const click = (selector: string) => act(async () => div.querySelector<HTMLElement>(selector)!.click())
const press = (name: string) => act(async () => {
  const button = [...div.querySelectorAll('button')].find(item => item.textContent === name)
  expect(button).toBeTruthy()
  button!.click()
})
const first = () => div.querySelector('tbody td')?.textContent

it('parses quoted delimiters, escaped quotes, embedded CRLF, BOM, tabs and trailing blanks', () => {
  expect(resultFormat('logs/METRICS.CSV')).toBe('csv')
  expect(resultFormat('image.csv.png')).toBeUndefined()
  expect(parseResult('\ufeffname,note,x\r\n"a,b","two ""words""\r\nnext",\r\n', 'csv')).toEqual({
    kind: 'table', grid: { columns: ['name', 'note', 'x'], rows: [['a,b', 'two "words"\r\nnext', '']] },
  })
  expect(parseResult('c1\tc2\n1\t"2\t3"', 'tsv')).toMatchObject({ grid: { rows: [['1', '2\t3']] } })
})

it('falls back safely on invalid, overly deep and excessively wide inputs', () => {
  for (const bad of ['a,b\n1', 'a,b\n"bad', 'a,b\n"bad"oops,2', ','.repeat(256)]) {
    expect(parseResult(bad, 'csv').kind).toBe('error')
  }
  expect(parseResult('['.repeat(101) + ']'.repeat(101), 'json').kind).toBe('error')
  expect(parseResult('{"cells":[],"nbformat":3}', 'ipynb').kind).toBe('error')
})

it('sorts numeric measurements in both directions and restores the unchanged source', async () => {
  const source = 'step,loss\n002,10\n001,2\n003,-1e-2\n004,'
  await read('metrics.csv', source)
  const sort = 'thead th:nth-child(3) button'
  await click(sort)
  expect(first()).toBe('003')
  await click(sort)
  expect(first()).toBe('002')
  expect(div.querySelector('tbody tr:last-child td')?.textContent).toBe('004')
  await click(sort)
  expect(first()).toBe('002')
  await click('.grid-tools input[type=checkbox]')
  expect(first()).toBe('step')
  await press('Source')
  expect(div.querySelector('.reader-code code')?.textContent).toBe(source)
  expect(api.file).toHaveBeenCalledTimes(1)
})

it('paginates and filters all records without triggering the fullscreen shortcut', async () => {
  await read('test.tsv', 'run\tscore\n' + Array.from({ length: 55 }, (_, i) => 'test' + i + '\t' + i).join('\n'))
  await press('Next')
  expect(first()).toBe('test50')
  const input = div.querySelector<HTMLInputElement>('[aria-label="Filter rows"]')!
  await act(async () => {
    input.focus()
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'f', bubbles: true }))
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'test12')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(first()).toBe('test12')
  expect(div.querySelectorAll('tbody tr')).toHaveLength(1)
  expect(div.querySelector('.reader-tabs')).toBeTruthy()
})

it('opens JSON records as a table and retains exact numeric text and literal markup', async () => {
  await read('results.json', '[{"id":9007199254740993,"name":"<script>"},{"loss":1.2300}]')
  expect(first()).toBe('9007199254740993')
  expect(div.querySelector('tbody')?.textContent).toContain('1.2300')
  expect(div.querySelector('script')).toBeNull()
  await press('Tree')
  expect(div.querySelectorAll('.json-children .json-branch')).toHaveLength(2)
  await click('.json-children .json-branch')
  expect(div.querySelector('.result-tree')?.textContent).toContain('<script>')
  expect(div.querySelector('script')).toBeNull()
})

it('expands nested structures on demand in bounded groups', async () => {
  await read('summary.json', JSON.stringify({ series: Array.from({ length: 150 }, (_, i) => i) }))
  expect(div.querySelector('.json-leaf')).toBeNull()
  await click('.json-children .json-branch')
  expect(div.querySelectorAll('.json-leaf')).toHaveLength(80)
  await press('Show 70 more')
  expect(div.querySelectorAll('.json-leaf')).toHaveLength(150)
})

it('keeps malformed JSON readable as escaped original source', async () => {
  const broken = '{"bad":<img src=x>}'
  await read('summary.json', broken)
  expect(div.querySelector('[role=alert]')?.textContent).toContain('Invalid JSON')
  expect(div.querySelector('.reader-code code')?.textContent).toBe(broken)
  expect(div.querySelector('img')).toBeNull()
})

it('opens a search citation at the original line and can return to the rendered view', async () => {
  await read('summary.json', '{\n  "mean": 0.25\n}', 2)
  expect(div.querySelector('.reader-code mark')?.textContent).toContain('0.25')
  await press('Tree')
  expect(div.querySelector('.json-leaf')?.textContent).toContain('mean')
  await press('Source')
  expect(div.querySelector('.reader-code mark')?.textContent).toContain('0.25')
  expect(location.search).toContain('line=2')
})

it('renders notebook math, pinned figures, code, streams, errors and zoomable saved plots', async () => {
  await read('report.ipynb', JSON.stringify({ nbformat: 4, cells: [
    { cell_type: 'markdown', source: ['# Results\n', '$x^2$ ![plot](plot.png) ![remote](https://outside.test/image.png)'] },
    { cell_type: 'code', execution_count: 3, source: ['print("hello")'], outputs: [
      { output_type: 'stream', text: ['hello\n', 'world'] },
      { output_type: 'display_data', data: { 'image/png': [png], 'text/plain': 'plot' } },
      { output_type: 'execute_result', data: { 'text/plain': 'accuracy 99%' } },
      { output_type: 'error', traceback: ['\x1b[31mValueError\x1b[0m', 'line two'] },
    ] },
  ] }))
  expect(div.querySelector('.result-notebook h1')?.textContent).toBe('Results')
  expect(div.querySelector('.katex')).toBeTruthy()
  expect(div.querySelector('.reader-prose img')?.getAttribute('src')).toBe(api.rawFileUrl('trial', 'plot.png', commit))
  expect(div.querySelectorAll('img')).toHaveLength(2)
  expect(div.querySelector('.cell-outputs')?.textContent).toContain('hello\nworld')
  expect(div.querySelector('.cell-outputs')?.textContent).toContain('accuracy 99%')
  expect(div.querySelector('.error')?.textContent).toBe('ValueError\nline two')
  await press('Hide code')
  expect(div.querySelector('.cell-input')).toBeNull()
  await press('Zoom plot')
  expect(div.querySelector('.reader-canvas img')?.getAttribute('src')).toBe('data:image/png;base64,' + png)
  await press('Close zoom')
  await press('Show code')
  expect(div.querySelector('.cell-input')?.textContent).toContain('In [3]')
})

it('never executes or inserts active notebook content, even with trusted metadata', async () => {
  const markup = '<script>bad()</script><img src="https://outside.test/image.png">'
  await read('report.ipynb', JSON.stringify({ nbformat: 4, cells: [
    { cell_type: 'markdown', source: markup },
    { cell_type: 'code', source: markup, metadata: { trusted: true }, outputs: [
      { output_type: 'display_data', data: { 'text/html': markup, 'text/plain': 'safe fallback' } },
      { output_type: 'display_data', data: { 'image/svg+xml': markup, 'image/png': btoa(markup) } },
      { output_type: 'execute_result', data: { 'application/javascript': markup } },
    ] },
  ] }))
  expect(div.querySelector('img, script, svg, iframe')).toBeNull()
  expect(div.querySelector('.cell-outputs')?.textContent).toContain('safe fallback')
  expect(div.querySelector('.cell-outputs')?.textContent).toContain('Unsupported output')
})

it('orders large IDs and close measurements without rounding them to the same value', async () => {
  await read('measurements.json', '[' +
    '{"id":9007199254740993,"v":1.0000000000000002},' +
    '{"id":9007199254740992,"v":1.0000000000000001},' +
    '{"id":9007199254740994,"v":1.00000000000000001}]')
  await click('thead th:nth-child(2) button')
  expect(first()).toBe('9007199254740992')
  await click('thead th:nth-child(3) button')
  expect(first()).toBe('9007199254740994')
})

it('sorts signed exponents, equivalent decimals and zeros stably with blanks last', async () => {
  await read('metrics.csv', 'run,loss\na,1e-400\nb,-0.00\nc,-1e-400\nd,\ne,-.125\nf,-12.50e-2\ng,2e400\nh,35.')
  const order = () => [...div.querySelectorAll('tbody tr td:first-of-type')].map(cell => cell.textContent).join('')
  const sort = 'thead th:nth-child(3) button'
  await click(sort)
  expect(order()).toBe('efcbahgd')
  await click(sort)
  expect(order()).toBe('ghabcefd')
})
