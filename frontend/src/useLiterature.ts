import { useEffect, useState } from 'react'
import { api, toApiError } from './api'
import type { LiteratureReport } from './types'

// The dialog and both graph views share one snapshot while any is active.
// Graph refreshes never schedule another repository scan.
export function useLiterature(enabled: boolean) {
  const [report, setReport] = useState<LiteratureReport>()
  const [error, setError] = useState('')
  const [version, setVersion] = useState(0)
  function rescan() {
    setError('')
    setReport(undefined)
    setVersion(v => v + 1)
  }
  useEffect(() => {
    if (!enabled) {
      setReport(undefined)
      setError('')
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    // StrictMode immediately discards its first mount.
    queueMicrotask(async () => {
      if (signal.aborted) return
      try {
        const value = await api.literature(signal)
        if (!signal.aborted) setReport(value)
      } catch (reason) {
        if (!signal.aborted) setError(toApiError(reason).message)
      }
    })
    return () => controller.abort()
  }, [enabled, version])
  return { report, error, rescan }
}

export type LiteratureScan = ReturnType<typeof useLiterature>
