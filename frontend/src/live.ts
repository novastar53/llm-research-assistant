import { useEffect, useState } from 'react'
import { api, ApiClientError } from './api'
import type { Excerpt } from './evidence'
import type { ExplorerState } from './state'
import type { Graph } from './types'

export function changed(graph: Graph, heads: Record<string, string>) {
  return graph.nodes.length !== Object.keys(heads).length ||
    graph.nodes.some(node => heads[node.manifest.id] !== node.commit)
}

export function snapshot({ graph, selection }: ExplorerState) {
  const heads = new Map(graph?.nodes.map(node => [node.manifest.id, node.commit]))
  return Array.from(selection, ([id, rev]) => ({
    id, commit: rev.kind === 'pinned' ? rev.commit : heads.get(id)!,
  }))
}

export function publishSelection(experiments: ReturnType<typeof snapshot>, excerpt?: Excerpt, pins?: Excerpt[]) {
  if (pins?.length) return api.share(experiments, excerpt, pins)
  return excerpt ? api.share(experiments, excerpt) : api.share(experiments)
}

export function useLive(state: ExplorerState, refresh: () => void, busy: boolean, excerpt?: Excerpt, pins?: Excerpt[]) {
  const [live, setLive] = useState(true)
  const [offline, setOffline] = useState(false)
  const [syncError, setSyncError] = useState(false)
  const [excerptError, setExcerptError] = useState('')
  const { graph, stale } = state
  const [accepted, setAccepted] = useState<string | null>(null)
  const payload = graph ? JSON.stringify({ experiments: snapshot(state), excerpt, pins }) : null
  useEffect(() => {
    setExcerptError('')
    if (!payload) return
    let active = true
    let sequence = 0
    let retry: number | undefined
    function send() {
      if (!active || document.hidden || !document.hasFocus()) return
      window.clearTimeout(retry)
      const current = ++sequence
      const { experiments, excerpt, pins } = JSON.parse(payload!)
      void publishSelection(experiments, excerpt, pins).then(() => {
        if (!active || sequence !== current) return
        setAccepted(payload)
        setExcerptError('')
      }).catch(error => {
        if (!active || sequence !== current) return
        if (!excerpt || !(error instanceof ApiClientError) || error.status >= 500) throw error
        // Replace an older quotation even when the new excerpt is refused.
        setExcerptError((excerpt.type ? 'Result' : 'Text') + ' not shared. ' + error.message)
        if (!document.hidden && document.hasFocus()) return publishSelection(experiments, undefined, pins)
      }).then(() => {
        if (active && sequence === current) setSyncError(false)
      }).catch(() => {
        if (!active || sequence !== current) return
        setSyncError(true)
        retry = window.setTimeout(send, 5000)
      })
    }
    send()
    window.addEventListener('focus', send)
    document.addEventListener('visibilitychange', send)
    return () => {
      active = false
      window.clearTimeout(retry)
      window.removeEventListener('focus', send)
      document.removeEventListener('visibilitychange', send)
    }
  }, [payload])

  useEffect(() => {
    if (!live || busy) return
    const controller = new AbortController()
    let checking = false
    async function check() {
      if (document.hidden || checking) return
      if (!graph || stale) return refresh()
      checking = true
      try {
        const heads = await api.heads(controller.signal)
        if (controller.signal.aborted || document.hidden) return
        setOffline(false)
        if (changed(graph, heads)) refresh()
      } catch {
        if (!controller.signal.aborted) setOffline(true)
      } finally {
        checking = false
      }
    }
    const timer = window.setInterval(check, 5000)
    document.addEventListener('visibilitychange', check)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [graph, stale, live, busy, refresh])
  const canPin = !!excerpt && payload === accepted && !syncError && !excerptError
  return { live, setLive, offline, syncError, excerptError, canPin }
}
