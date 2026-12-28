import { act } from 'react'
import { vi } from 'vitest'

// Rendering the reader can mount another lazy boundary (results, then notebook).
// Flush actual imports and React commits without sleeping or advancing app timers.
export async function settleFeatures(host: ParentNode) {
  for (let i = 0; i < 4 && host.querySelector('[data-loading-feature]'); i++) {
    await act(async () => { await vi.dynamicImportSettled() })
  }
}
