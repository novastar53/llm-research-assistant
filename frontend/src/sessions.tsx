import { useEffect, useRef, useState } from 'react'
import { getJson, postJson } from './api'
import type { Excerpt } from './evidence'
import { route } from './workspace'

export interface Research {
  experiments: { id: string; commit: string }[]
  focus: string | null
  excerpt?: Excerpt
  pinned_excerpts?: Excerpt[]
}

export interface Session {
  id: string
  alias: string | null
  name: string
  repository: string
  revision: number
  ownership?: { state: 'attached' | 'detached' | 'unknown'; agent?: 'codex' | 'claude' | null }
}

export interface SavedSession extends Session {
  research: Research
}

declare global {
  interface Window {
    startResearchSession?: (name: string, alias: string) => Promise<string>
  }
}

export const sessionApi = {
  list: () => getJson<Session[]>('/api/explorer/sessions'),
  create: (name: string, research: Research) =>
    postJson<Session>('/api/explorer/sessions', { name, research }),
  read: (id: string) => getJson<SavedSession>('/api/explorer/research?session=' + id),
  update: (id: string, revision: number, research: Research) =>
    postJson<{ revision: number }>('/api/explorer/research?session=' + id + '&revision=' + revision, research),
}

const transferKey = 'explorer:agent-session-transfer'

// Carry only an ID across an explicit repository switch. A normal reload detaches.
export function transfer(id: string, alias: string) {
  sessionStorage.setItem(transferKey, JSON.stringify({ id, alias }))
  window.location.assign('/repos/' + encodeURIComponent(alias))
}

export function pendingSession(): string | undefined {
  try {
    const item = JSON.parse(sessionStorage.getItem(transferKey) ?? 'null')
    if (route.alias && item?.alias === route.alias && /^[a-f0-9]{32}$/.test(item.id)) return item.id
  } catch { /* optional */ }
}

export function clearTransfer() {
  try { sessionStorage.removeItem(transferKey) } catch { /* optional */ }
}

export function SessionPicker({ active, change, busy }: {
  active?: Session; change: (session?: Session) => void; busy: boolean
}) {
  const [items, setItems] = useState<Session[]>([])
  const [message, setMessage] = useState('')
  const panel = useRef<HTMLDetailsElement>(null)
  const request = useRef(0)
  useEffect(() => {
    function close(e: Event) {
      if (panel.current && !panel.current.contains(e.target as Node)) panel.current.open = false
    }
    document.addEventListener('pointerdown', close)
    return () => document.removeEventListener('pointerdown', close)
  }, [])
  function choose(item?: Session) {
    panel.current!.open = false
    change(item)
  }
  return <details className="agent-sessions" ref={panel} onToggle={e => {
    const current = ++request.current
    if (!e.currentTarget.open) return
    setMessage('Loading sessions…')
    void sessionApi.list().then(rows => {
      if (current !== request.current) return
      setItems(rows)
      setMessage(rows.length ? '' : 'Start a session from Open in Agent or scientist session create.')
    }).catch(() => {
      if (current === request.current) setMessage('Sessions require a local Explorer.')
    })
  }} onKeyDown={e => { if (e.key === 'Escape') panel.current!.open = false }}>
    <summary title={active ? active.name + ' · ' + active.id : 'Choose a research session'}>
      {active ? active.name + ' · ' + active.id.slice(0, 6) : busy ? 'Please wait…' : 'Sessions'}
    </summary>
    <div className="session-menu">
      <button disabled={busy} onClick={() => choose()}>Independent exploration</button>
      {message ? <small>{message}</small> : items.map(item => <button key={item.id}
        aria-pressed={active?.id === item.id} disabled={busy} onClick={() => choose(item)}>
        <strong>{item.name}</strong> · {item.repository} · {item.id.slice(0, 6)}
        {item.ownership && <small>{item.ownership.state === 'attached'
          ? (item.ownership.agent === 'codex' ? 'Codex attached'
            : item.ownership.agent === 'claude' ? 'Claude attached' : 'Agent attached')
          : item.ownership.state === 'detached' ? 'Detached' : 'Ownership unknown'}</small>}
      </button>)}
    </div>
  </details>
}
