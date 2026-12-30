import { useLayoutEffect, useRef, useState } from 'react'
import { sessionApi, type Session } from './sessions'
import './sessions.css'

export function SessionDashboard({ active, change, busy, renamed, detachedOnly, onClose }: {
  detachedOnly: boolean
  onClose: () => void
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
  const [filter, setFilter] = useState(detachedOnly)
  const panel = useRef<HTMLDialogElement>(null)
  const request = useRef(0)
  useLayoutEffect(() => {
    const dialog = panel.current!
    dialog.showModal()
    refresh()
    return () => {
      request.current++
      dialog.close()
    }
  }, [])
  function choose(item?: Session) {
    onClose()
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

  const available = items.filter(item => item.ownership?.state === 'detached')
  const visible = filter ? available : items
  return <dialog className="sessions" ref={panel} aria-labelledby="sessions-title"
    onKeyDown={event => event.stopPropagation()}
    onCancel={e => { e.preventDefault(); if (!working) onClose() }}>
    <header>
      <div>
        <h2 id="sessions-title">Research sessions</h2>
        <p>{active ? 'Inspecting ' + active.name + ' · ' + active.id.slice(0, 6) : 'Independent exploration'}</p>
      </div>
      <button disabled={disabled} onClick={refresh}>Refresh status</button>
      <button aria-label="Dismiss sessions" disabled={working} onClick={onClose}>×</button>
    </header>
    <div className="session-toolbar">
      <label><input type="checkbox" checked={filter} disabled={working}
        onChange={event => { setFilter(event.target.checked); setEdit(undefined); setError('') }} />
        Detached only</label>
      {!message && <span>{available.length} detached · {items.length} total</span>}
      {active && <button disabled={disabled} onClick={() => choose()}>Independent exploration</button>}
    </div>
    <div className="session-list">
      {error && <div role="alert">{error}</div>}
      {!message && !visible.length && <p role="status">No detached sessions. Exit an attached agent and refresh status.</p>}
      {message ? <p role="status">{message}</p> : visible.map(item => {
        const detached = item.ownership?.state === 'detached'
        const status = detached ? 'Detached' : item.ownership?.state !== 'attached' ? 'Ownership unknown'
          : item.ownership.agent === 'codex' ? 'Codex attached'
          : item.ownership.agent === 'claude' ? 'Claude attached' : 'Agent attached'
        const action = edit?.id === item.id ? edit.action : null
        const canAttach = detached && !disabled && /^[0-9a-f]{32}$/.test(item.id)
        return <section className="session-item" data-editing={!!action} key={item.id} aria-label={item.name}>
          <button className="session-inspect" aria-pressed={active?.id === item.id}
            disabled={disabled} onClick={() => choose(item)} title={item.id}>
            <strong>{item.name}</strong><span data-state={item.ownership?.state}>{status}</span>
            <small>{item.alias || item.repository} · {item.id.slice(0, 6)} · Revision {item.revision}</small>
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
            <p>Run one command from the original repository root, or use the Mac app. Automatic mode resumes the saved workspace or prepares a checkout for a single selection. Use <code>--workspace repository</code> to stay in the original folder.</p>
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
  </dialog>
}

function AttachCommands({ item }: { item: Session }) {
  const [custom, setCustom] = useState(false)
  const config = custom ? ' --repos "/path/to/repos.toml"' : ''
  return <>
    {item.alias && <label><input type="checkbox" checked={custom}
      onChange={event => setCustom(event.target.checked)} /> Use a custom --repos file</label>}
    {custom && <p>Replace /path/to/repos.toml with the absolute path to the file used to start Explorer.</p>}
    {['codex', 'claude'].map(agent => <code key={agent}>
      scientist{config} session attach {item.id} --agent {agent} --expect-revision {item.revision} --workspace auto
    </code>)}
  </>
}
