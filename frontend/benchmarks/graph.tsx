import '@xyflow/react/dist/style.css'
import '../src/styles.css'
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'

import { GraphPane } from '../src/GraphPane'
import type { GraphNavigation } from '../src/agent'
import { fixture, id, sizes } from './fixture'

const stage = document.querySelector<HTMLElement>('#stage')!
const run = document.querySelector<HTMLButtonElement>('#run')!
const size = document.querySelector<HTMLSelectElement>('#size')!
const report = document.querySelector<HTMLElement>('#report')!
for (const n of sizes) size.add(new Option(String(n), String(n)))
size.value = '500'
const root = createRoot(stage)
const noop = () => {}
const empty = new Set<string>()
const papers = {
  mode: 'experiments', scan: { report: undefined, error: '', rescan: noop },
  open: noop, change: noop, clearFocus: noop,
} as const

const frame = () => new Promise<number>(resolve => requestAnimationFrame(resolve))
const mounted = () => stage.querySelectorAll('.exp-node').length
function percentile(samples: number[], fraction: number) {
  const sorted = [...samples].sort((a, b) => a - b)
  return sorted[Math.ceil(fraction * sorted.length) - 1]
}

async function measure(n: number) {
  flushSync(() => root.render(null))
  await frame()
  const graph = fixture(n)
  let navigation: GraphNavigation | undefined
  function select(i: number) {
    flushSync(() => root.render(<GraphPane graph={graph} theme="dark" papers={papers}
      selectedId={id(i)} included={new Set([id(i)])} searchMatches={empty} hasSearch={false}
      navigation={navigation} onSelect={noop} onTraverse={noop} />))
  }

  // Wait for a mounted target and two stable frames, including batched fitView work.
  async function settle(i?: number, intervals: number[] = []) {
    const viewport = stage.querySelector<HTMLElement>('.react-flow__viewport')!
    const start = performance.now()
    let previous = '', stable = 0, last = 0
    while (performance.now() - start < 30000) {
      const now = await frame()
      if (document.hidden) throw new Error('Keep this tab visible during measurement.')
      const transform = viewport.style.transform
      if (last && previous !== transform) intervals.push(now - last)
      // At minimum zoom the root can be outside the initial viewport.
      const ready = i === undefined ? !!stage.querySelector('.exp-node')
        : stage.querySelector('.exp-node--selected .exp-node__id')?.textContent === id(i)
      stable = ready && previous === transform ? stable + 1 : 0
      if (stable >= 2) return
      last = now
      previous = transform
    }
    throw new Error('Target failed to settle. Expand collapsed branches and retry.')
  }

  const start = performance.now()
  select(0)
  await settle()
  const startupMs = performance.now() - start
  const overviewCards = mounted()
  const leaf = 2 ** Math.floor(Math.log2(n)) - 1
  const intervals: number[] = []
  const navigationMs: number[] = []
  for (const target of [leaf, 0, leaf]) {
    const t = performance.now()
    navigation = { request: String(t), fit: true, ids: target ? [id(leaf), id(leaf + 1)] : [id(0)] }
    select(target)
    await settle(target, intervals)
    navigationMs.push(performance.now() - t)
  }
  const selectionMs: number[] = []
  for (let i = 0; i < 9; i++) {
    await frame()
    const t = performance.now()
    const target = leaf + (i + 1) % 2
    select(target)
    do {
      await frame()
      if (performance.now() - t > 10000) throw new Error('Selection failed to appear.')
    } while (stage.querySelector('.exp-node--selected .exp-node__id')?.textContent !== id(target))
    selectionMs.push(performance.now() - t)
  }
  const heap = (performance as Performance & { memory?: { usedJSHeapSize: number } }).memory
  return {
    experiments: n, edges: graph.edges.length, overviewCards, focusedCards: mounted(),
    startupMs, selectionFrameMedianMs: percentile(selectionMs, 0.5),
    navigationSettledMedianMs: percentile(navigationMs, 0.5),
    movingFrameSamples: intervals.length,
    movingFrameMedianMs: percentile(intervals, 0.5) ?? null,
    movingFrameP95Ms: percentile(intervals, 0.95) ?? null,
    sampledHeapMiB: heap ? heap.usedJSHeapSize / 2 ** 20 : null,
  }
}

run.onclick = async () => {
  run.disabled = size.disabled = true
  report.textContent = 'Measuring…'
  try {
    report.textContent = JSON.stringify(await measure(Number(size.value)),
      (_, value) => typeof value === 'number' ? Number(value.toFixed(2)) : value, 2)
  } catch (error) {
    report.textContent = String(error)
  } finally {
    run.disabled = size.disabled = false
  }
}
