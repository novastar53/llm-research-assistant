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
  updated_at?: string
  experiment_count?: number
  pin_count?: number
  ownership?: { state: 'attached' | 'detached' | 'unknown'; agent?: 'codex' | 'claude' | null }
}

export interface SavedSession extends Session {
  research: Research
}

declare global {
  interface Window {
    explorerNativeAttach?: boolean
    startResearchSession?: (name: string, alias: string) => Promise<string>
  }
}

export const sessionApi = {
  list: () => getJson<Session[]>('/api/explorer/sessions'),
  rename: (item: Session, name: string) =>
    postJson<Session>('/api/explorer/sessions/rename?session=' + item.id,
      { name, expected_update: item.updated_at }, undefined, item.alias ?? ''),
  close: (item: Session) =>
    postJson<{ closed: true }>('/api/explorer/sessions/close?session=' + item.id,
      { expected_update: item.updated_at }, undefined, item.alias ?? ''),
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

export function SessionPicker({ active, change, busy, renamed }: {
  renamed: (item: Session) => void
  active?: Session; change: (session?: Session) => void; busy: boolean
}) {
  const [items, setItems] = useState<Session[]>([])
  const [message, setMessage] = useState('')
  const [edit, setEdit] = useState<{ id: string; action: 'rename' | 'close' | 'attach' }>()
  const [name, setName] = useState('')
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const disabled = busy || working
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
  function refresh() {
    const current = ++request.current
    setEdit(undefined)
    setError('')
    setMessage('Loading sessions…')
    void sessionApi.list().then(rows => {
      if (current !== request.current) return
      setItems(rows)
      setMessage(rows.length ? '' : 'Start a session from Open in Agent or scientist session create.')
      const selected = rows.find(row => row.id === active?.id)
      if (selected && selected.name !== active?.name) renamed(selected)
    }).catch(() => {
      if (current === request.current) setMessage('Could not load sessions. Check the local Explorer and refresh.')
    })
  }

  async function save(item: Session, action: 'rename' | 'close') {
    if (disabled || !item.updated_at) return
    setWorking(true)
    setError('')
    try {
      if (action === 'rename') {
        const result = await sessionApi.rename(item, name.trim())
        setItems(rows => rows.map(row => row.id === item.id ? result : row))
        renamed(result)
      } else {
        await sessionApi.close(item)
        if (active?.id === item.id) choose()
        else refresh()
      }
      setEdit(undefined)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save. Refresh and try again.')
    } finally {
      setWorking(false)
    }
  }

  return <details className="agent-sessions" ref={panel} onToggle={e => {
    if (!e.currentTarget.open) { request.current++; return }
    if (!working) refresh()
  }} onKeyDown={e => { if (e.key === 'Escape') panel.current!.open = false }}>
    <summary title={active ? active.name + ' · ' + active.id : 'Choose a research session'}>
      {active ? active.name + ' · ' + active.id.slice(0, 6) : busy ? 'Please wait…' : 'Sessions'}
    </summary>
    <div className="session-menu">
      <div className="session-controls">
        <button disabled={disabled} onClick={() => choose()}>Independent exploration</button>
        <button disabled={disabled} onClick={refresh}>Refresh status</button>
      </div>
      {error && <div role="alert">{error}</div>}
      {message ? <small role="status">{message}</small> : items.map(item => {
        const detached = item.ownership?.state === 'detached'
        const status = detached ? 'Detached' : item.ownership?.state !== 'attached' ? 'Ownership unknown'
          : item.ownership.agent === 'codex' ? 'Codex attached'
          : item.ownership.agent === 'claude' ? 'Claude attached' : 'Agent attached'
        const action = edit?.id === item.id ? edit.action : null
        const canAttach = detached && !disabled && /^[0-9a-f]{32}$/.test(item.id)
        return <section className="session-item" key={item.id} aria-label={item.name}>
          <button className="session-inspect" aria-pressed={active?.id === item.id}
            disabled={disabled} onClick={() => choose(item)} title={item.id}>
            <strong>{item.name}</strong><span>{status}</span>
            <small>{item.repository} · {item.id.slice(0, 6)} · Revision {item.revision}</small>
            <small>{item.experiment_count ?? 0} {item.experiment_count === 1 ? 'experiment' : 'experiments'}
              {' · '}{item.pin_count ?? 0} {item.pin_count === 1 ? 'pin' : 'pins'} · Inspect →</small>
          </button>
          {action === 'rename' ? <form className="session-controls" onSubmit={e => {
            e.preventDefault()
            if (name.trim()) void save(item, 'rename')
          }}>
            <input autoFocus aria-label="Session name" maxLength={80} value={name}
              disabled={disabled} onChange={e => setName(e.target.value)} />
            <button disabled={disabled || !name.trim()}>Save</button>
            <button type="button" disabled={working} onClick={() => setEdit(undefined)}>Cancel</button>
          </form> : action === 'close' ? <>
            <p>Close “{item.name}” and delete its saved selection? Git files and runs are kept.</p>
            <div className="session-controls">
              <button disabled={disabled || !detached} onClick={() => void save(item, 'close')}>Confirm close</button>
              <button disabled={working} onClick={() => setEdit(undefined)}>Cancel</button>
            </div>
          </> : action === 'attach' ? <>
            <p>Run one command from the original repository root, or use the Mac app.</p>
            <AttachCommands item={item} />
            <button onClick={() => setEdit(undefined)}>Done</button>
          </> : <div className="session-controls">
            {window.explorerNativeAttach && canAttach
              ? <a href={'/attach-session/' + item.id}>Attach agent…</a>
              : <button disabled={!canAttach} onClick={() => setEdit({ id: item.id, action: 'attach' })}>Attach agent…</button>}
            <button disabled={disabled || !item.updated_at} onClick={() => {
              setName(item.name)
              setEdit({ id: item.id, action: 'rename' })
            }}>Rename</button>
            <button disabled={disabled || !detached || !item.updated_at}
              onClick={() => setEdit({ id: item.id, action: 'close' })}>Close</button>
          </div>}
        </section>
      })}
    </div>
  </details>
}

function AttachCommands({ item }: { item: Session }) {
  const [custom, setCustom] = useState(false)
  const config = custom ? ' --repos "/path/to/repos.toml"' : ''
  return <>
    {item.alias && <label><input type="checkbox" checked={custom}
      onChange={event => setCustom(event.target.checked)} /> Use a custom --repos file</label>}
    {custom && <p>Replace /path/to/repos.toml with the absolute path to the file used to start Explorer.</p>}
    {['codex', 'claude'].map(agent => <code key={agent}>
      scientist{config} session attach {item.id} --agent {agent} --expect-revision {item.revision}
    </code>)}
  </>
}
