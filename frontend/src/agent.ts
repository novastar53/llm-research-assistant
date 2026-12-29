import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { route, scoped } from './workspace'

export type Navigation = { request_id: string } & (
  | { action: 'show'; id: string; commit: string }
  | { action: 'open'; id: string; commit: string; path: string; line?: number }
  | { action: 'highlight'; ids: string[]; direction?: 'parents' | 'children' | 'ancestors' | 'descendants' | 'siblings'; fit: boolean }
  | { action: 'fit'; ids: string[] }
  | { action: 'graph' | 'clear' }
  | { action: 'switch'; alias: string }
)

export interface GraphNavigation {
  ids: string[]
  fit: boolean
  request: string
}

const resumeKey = 'explorer:agent-switch'
function resumeId(): string | null {
  try {
    const switchTo = JSON.parse(sessionStorage.getItem(resumeKey) ?? 'null')
    return route.alias && switchTo?.alias === route.alias && /^[a-f0-9]{32}$/.test(switchTo.id)
      ? switchTo.id : null
  } catch { return null }
}

type Apply = (command: Navigation, signal: AbortSignal) => Promise<void>

/** One opt-in per tab. Only a live, server-confirmed alias switch survives a reload. */
export function useAgent(ready: boolean, apply: Apply, session?: string) {
  const latest = useRef(apply)
  useLayoutEffect(() => { latest.current = apply })
  const [resume, setResume] = useState(resumeId)
  const [enabled, setEnabled] = useState(Boolean(resume))
  const [connected, setConnected] = useState(false)
  const [message, setMessage] = useState('')
  useEffect(() => {
    try { sessionStorage.removeItem(resumeKey) } catch { /* optional except when switching */ }
  }, [])
  useEffect(() => {
    if (!enabled || !ready) return
    const controller = new AbortController()
    const { signal } = controller
    const query = session ? '?session=' + session : ''
    const url = scoped('/api/explorer/events' + (resume ? '?resume=' + resume : query))
    const stream = new EventSource(url)
    function close() {
      controller.abort()
      stream.close()
    }
    function disconnected() {
      if (signal.aborted) return
      close()
      setEnabled(false)
      setConnected(false)
      setResume(null)
      setMessage('Agent disconnected. Check that only one local tab is following, then enable Follow agent again.')
    }
    stream.onopen = () => {
      if (!signal.aborted) setConnected(true)
    }
    stream.onerror = disconnected
    stream.onmessage = async event => {
      if (signal.aborted) return
      let command: Navigation
      try {
        command = JSON.parse(event.data)
      } catch { disconnected(); return }
      // Cancel late responses before the server's 12-second acknowledgement deadline.
      const timeout = window.setTimeout(disconnected, 11000)
      let ok = false
      try {
        setMessage('')
        if (command.action === 'switch' && command.alias !== route.alias) {
          if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(command.alias)) throw new Error()
          sessionStorage.setItem(resumeKey, JSON.stringify({ alias: command.alias, id: command.request_id }))
          window.location.assign('/repos/' + command.alias)
          return // The new page acknowledges the switch when its stream connects.
        }
        await latest.current(command, signal)
        ok = true
      } catch {
        if (!signal.aborted) setMessage('Could not display the requested target. Check the repository and revision.')
      } finally {
        window.clearTimeout(timeout)
      }
      if (signal.aborted) return
      try {
        const response = await fetch(scoped('/api/explorer/ack' + query), {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
          body: JSON.stringify({ request_id: command.request_id, ok }),
        })
        if (!response.ok) disconnected()
      } catch { disconnected() }
    }
    window.addEventListener('pagehide', disconnected)
    return () => {
      window.removeEventListener('pagehide', disconnected)
      close()
    }
  }, [enabled, ready, resume, session])
  function follow(value: boolean) {
    setResume(null)
    setMessage('')
    setConnected(false)
    setEnabled(value)
  }
  return { enabled, connected, follow, message }
}
