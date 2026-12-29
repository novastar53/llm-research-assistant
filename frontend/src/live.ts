import { useEffect, useMemo, useRef, useState } from 'react'
import { sessionApi } from './sessions'
import { api, ApiClientError } from './api'
import type { Excerpt } from './evidence'
import type { ExplorerState } from './state'
import { graphIndex } from './graphIndex'
import type { Graph } from './types'

export function changed(graph: Graph, heads: Record<string, string>) {
  return graph.nodes.length !== Object.keys(heads).length ||
    graph.nodes.some(node => heads[node.manifest.id] !== node.commit)
}

export function snapshot({ graph, selection }: Pick<ExplorerState, 'graph' | 'selection'>) {
  if (!graph) return []
  const index = graphIndex(graph)
  return Array.from(selection, ([id, rev]) => ({
    id, commit: rev.kind === 'pinned' ? rev.commit : index.get(id)!.commit,
  }))
}

export function publishSelection(experiments: ReturnType<typeof snapshot>, excerpt?: Excerpt, pins?: Excerpt[]) {
  if (pins?.length) return api.share(experiments, excerpt, pins)
  return excerpt ? api.share(experiments, excerpt) : api.share(experiments)
}

const delays = [5000, 10000, 30000, 60000]

export function useLive(
  state: ExplorerState, refresh: () => void, busy: boolean, excerpt?: Excerpt,
  pins?: Excerpt[], navigationRequest?: string, session?: string, suspended = false,
) {
  const [live, setLive] = useState(true)
  const [offline, setOffline] = useState(false)
  const [syncError, setSyncError] = useState(false)
  const [excerptError, setExcerptError] = useState('')
  const { graph, selection, stale } = state
  const [accepted, setAccepted] = useState<string | null>(null)
  const experiments = useMemo(() => snapshot({ graph, selection }), [graph, selection])
  const focus = session ? state.selectedId : undefined
  const payload = useMemo(() => graph && !suspended ? JSON.stringify({ experiments, excerpt, pins, focus }) : null,
    [graph, experiments, excerpt, pins, focus, suspended])
  useEffect(() => {
    setExcerptError('')
    if (!payload) return
    let active = true
    let sequence = 0
    let retry: number | undefined
    function send() {
      if (!active || (!session && (document.hidden || !document.hasFocus()))) return
      window.clearTimeout(retry)
      const current = ++sequence
      const { experiments, excerpt, pins } = JSON.parse(payload!)
      const share = (value?: Excerpt) => session
        ? sessionApi.update(session, { experiments, excerpt: value, pinned_excerpts: pins, focus: focus ?? null })
        : publishSelection(experiments, value, pins)
      void share(excerpt).then(() => {
        if (!active || sequence !== current) return
        setAccepted(payload)
        setExcerptError('')
      }).catch(error => {
        if (!active || sequence !== current) return
        if (!excerpt || !(error instanceof ApiClientError) || error.status >= 500) throw error
        // Replace an older quotation even when the new excerpt is refused.
        setExcerptError((excerpt.type ? 'Result' : 'Text') + ' not shared. ' + error.message)
        if (!document.hidden && document.hasFocus()) return share()
      }).then(() => {
        if (active && sequence === current) setSyncError(false)
      }).catch(() => {
        if (!active || sequence !== current) return
        setSyncError(true)
        retry = window.setTimeout(send, 5000)
      })
    }
    send()
    if (!session) window.addEventListener('focus', send)
    if (!session) document.addEventListener('visibilitychange', send)
    return () => {
      active = false
      window.clearTimeout(retry)
      window.removeEventListener('focus', send)
      document.removeEventListener('visibilitychange', send)
    }
  }, [payload, session, focus])

  // A full reload temporarily disables this effect. Preserve its retry
  // interval across failed reloads, but start fresh after a successful one.
  const reloadStep = useRef(0)
  useEffect(() => {
    if (!live || (graph && !stale)) reloadStep.current = 0
    if (!live || busy) return
    let timer: number | undefined
    let pending: AbortController | undefined
    let step = reloadStep.current
    let lastCheck = performance.now()
    let lastActivity = -Infinity

    function schedule() {
      window.clearTimeout(timer)
      if (!document.hidden) timer = window.setTimeout(check, delays[step])
    }

    async function check() {
      if (document.hidden || pending) return
      window.clearTimeout(timer)
      lastCheck = performance.now()
      if (!graph || stale) {
        step = Math.min(step + 1, delays.length - 1)
        reloadStep.current = step
        refresh()
        schedule()
        return
      }
      const controller = new AbortController()
      pending = controller
      let updated = false
      try {
        const heads = await api.heads(controller.signal)
        if (controller.signal.aborted || document.hidden) return
        setOffline(false)
        if (changed(graph, heads)) {
          updated = true
          refresh()
        }
      } catch {
        if (!controller.signal.aborted) setOffline(true)
      } finally {
        if (pending === controller) {
          pending = undefined
          step = updated || performance.now() - lastActivity < delays[0]
            ? 0 : Math.min(step + 1, delays.length - 1)
          schedule()
        }
      }
    }

    // Wake a backed-off tab once. Frequent input must neither postpone the
    // next check indefinitely nor turn wheel events into a stream of requests.
    function wake() {
      if (document.hidden) return
      lastActivity = performance.now()
      if (!step) return
      reloadStep.current = 0
      step = 0
      if (pending) return
      window.clearTimeout(timer)
      const remaining = delays[0] - (lastActivity - lastCheck)
      if (remaining <= 0) void check()
      else timer = window.setTimeout(check, remaining)
    }

    function stop() {
      window.clearTimeout(timer)
      pending?.abort()
      pending = undefined
    }
    function visibility() {
      stop()
      reloadStep.current = 0
      step = 0
      lastActivity = performance.now()
      if (!document.hidden) void check()
    }
    const events = ['pointerdown', 'keydown', 'wheel', 'focus']
    schedule()
    for (const event of events) window.addEventListener(event, wake, { passive: true })
    document.addEventListener('visibilitychange', visibility)
    return () => {
      stop()
      for (const event of events) window.removeEventListener(event, wake)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [graph, stale, live, busy, refresh, navigationRequest])
  const canPin = !!excerpt && payload === accepted && !syncError && !excerptError
  return { live, setLive, offline, syncError, excerptError, canPin }
}
