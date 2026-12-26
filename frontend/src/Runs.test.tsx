// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'

import { api } from './api'
import { Runs } from './Runs'

it('checks only when open, filters verified pins, preserves stale rows and stops on close', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers()
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  const old = 'a'.repeat(40)
  const commit = 'b'.repeat(40)
  const onInspect = vi.fn()
  const run = {
    run_id: 'pilot', host: 'worker', source_commit: old, state: 'failed',
    start_at: '2026-12-01T10:00:00Z', finish_at: '2026-12-01T10:01:10Z', exit_status: 12,
  }
  const runs = vi.spyOn(api, 'runs').mockResolvedValue({
    runs: [run], unverified_count: 2,
  })
  const div = document.createElement('div')
  const root = createRoot(div)
  const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(30000) })
  try {
    await act(async () => root.render(<Runs id="trial" commit={commit} onInspect={onInspect} />))
    expect(runs).not.toHaveBeenCalled()
    const toggle = div.querySelector('button')!
    await act(async () => toggle.click())
    expect(div.textContent).toContain('2 repository records')
    expect(div.textContent).toContain('Exit 12')
    expect(div.textContent).toContain('1m 10s')
    div.querySelector<HTMLButtonElement>('article button')!.click()
    expect(onInspect).toHaveBeenCalledWith(old)
    const filter = div.querySelector('input')!
    await act(async () => filter.click())
    expect(div.textContent).toContain('No verified runs for this revision')
    await act(async () => filter.click())
    hidden.mockReturnValue(true)
    await tick()
    expect(runs).toHaveBeenCalledTimes(1)
    hidden.mockReturnValue(false)
    runs.mockRejectedValueOnce(new Error('offline'))
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(div.textContent).toContain('Stale results')
    expect(div.textContent).toContain('pilot')
    await act(async () => toggle.click())
    await tick()
    expect(runs).toHaveBeenCalledTimes(2)
  } finally {
    await act(async () => root.unmount())
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})
