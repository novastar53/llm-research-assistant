import { useLayoutEffect, useRef, useState } from 'react'
import { sessionApi, type Session, type SessionWorkspace } from './sessions'
import { CloseOptions, UnusedWorkspaces } from './WorkspaceCleanup'
import './sessions.css'

export function SessionDashboard({ active, change, busy, renamed, detachedOnly, onClose }: {
  detachedOnly: boolean
  onClose: () => void
  renamed: (item: Session) => void
  active?: Session; change: (session?: Session) => void; busy: boolean
}) {
  const [items, setItems] = useState<Session[]>([])
  const [workspaces, setWorkspaces] = useState<Record<string, SessionWorkspace>>({})
  const scans = useRef<AbortController>()
  const [message, setMessage] = useState('')
  const [edit, setEdit] = useState<{ id: string; action: 'rename' | 'close' | 'attach' }>()
  const [name, setName] = useState('')
  const [working, setWorking] = useState(false)
  const [unused, setUnused] = useState(false)
  const [generation, setGeneration] = useState(0)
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
      scans.current?.abort()
      dialog.close()
    }
  }, [])
  function choose(item?: Session) {
    onClose()
    change(item)
  }
  function refresh() {
    const current = ++request.current
    scans.current?.abort()
    const controller = new AbortController()
    scans.current = controller
    setWorkspaces({})
    setEdit(undefined)
    setError('')
    setMessage('Loading sessions…')
    void sessionApi.list().then(rows => {
      if (current !== request.current) return
      setItems(rows)
      setMessage(rows.length ? '' : 'Start a session from Open in Agent or scientist session create.')
      const selected = rows.find(row => row.id === active?.id)
      if (selected && selected.name !== active?.name) renamed(selected)
      // Render session controls immediately. Each repository finishes independently.
      for (const alias of new Set(rows.map(row => row.alias ?? ''))) {
        void sessionApi.workspaces(alias, controller.signal).catch((): Record<string, SessionWorkspace> => ({})).then(result => {
          if (current !== request.current) return
          const batch: Record<string, SessionWorkspace> = {}
          for (const row of rows) {
            if ((row.alias ?? '') !== alias) continue
            batch[row.id] = result[row.id] ?? {
              kind: 'unknown', dirty: null, warning: 'Workspace unavailable. Refresh status.',
            }
          }
          setWorkspaces(previous => ({ ...previous, ...batch }))
        })
      }
    }).catch(() => {
      if (current === request.current) setMessage('Could not load sessions. Check the local Explorer and refresh.')
    })
  }

  async function save(item: Session, action: 'rename' | 'close', token?: string) {
    if (disabled || !item.updated_at) return
    setWorking(true)
    setError('')
    try {
      if (action === 'rename') {
        const result = await sessionApi.rename(item, name.trim())
        setItems(rows => rows.map(row => row.id === item.id ? result : row))
        renamed(result)
      } else {
        if (token) await sessionApi.close(item, token)
        else await sessionApi.close(item)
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
      <button disabled={disabled} onClick={() => unused ? setGeneration(value => value + 1) : refresh()}>Refresh status</button>
      <button aria-label="Dismiss sessions" disabled={working} onClick={onClose}>×</button>
    </header>
    <div className="session-toolbar">
      <button disabled={disabled} onClick={() => {
        setUnused(!unused)
        setEdit(undefined)
        setError('')
        if (unused) refresh()
      }}>{unused ? '← Sessions' : 'Unused workspaces'}</button>
      {!unused && <>
        <label><input type="checkbox" checked={filter} disabled={working}
          onChange={event => { setFilter(event.target.checked); setEdit(undefined); setError('') }} />
          Detached only</label>
        {!message && <span>{available.length} detached · {items.length} total</span>}
        {active && <button disabled={disabled} onClick={() => choose()}>Independent exploration</button>}
      </>}
    </div>
    {unused ? <UnusedWorkspaces key={generation} disabled={disabled} setWorking={setWorking} /> : <div className="session-list">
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
          </form> : action === 'close' ? <CloseOptions item={item} workspace={workspaces[item.id]}
            disabled={disabled || !detached} cancel={() => setEdit(undefined)}
            close={token => void save(item, 'close', token)} /> : action === 'attach' ? <>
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
          {!action && <WorkspaceRow key={workspaces[item.id]?.kind ?? 'loading'} id={item.id} workspace={workspaces[item.id]} />}
        </section>
      })}
    </div>}
  </dialog>
}

const kinds = { managed: 'Managed', existing: 'Existing', repository: 'Repository', snapshot: 'Snapshot' }

function WorkspaceRow({ id, workspace }: { id: string; workspace?: SessionWorkspace }) {
  const [copy, setCopy] = useState<'idle' | 'copied' | 'manual'>('idle')
  if (!workspace) return <div className="session-workspace">Checking workspace…</div>
  if (workspace.kind === 'unknown') {
    return <div className="session-workspace workspace-warning" role="status">⚠ {workspace.warning}</div>
  }
  const { branch, commit, path, dirty, token, kind } = workspace
  const native = window.explorerNativeWorkspace && /^[a-f0-9]{32}$/.test(id) && /^[a-f0-9]{64}$/.test(token)
  const target = '/' + id + '/' + token
  const copyPath = async () => {
    try {
      await navigator.clipboard.writeText(path)
      setCopy('copied')
    } catch {
      setCopy('manual')
    }
  }
  return <div className="session-workspace" aria-label="Assigned workspace" role="group">
    <div className="workspace-facts">
      <span className="workspace-kind">{kinds[kind]}</span>
      <strong title={branch ?? 'Detached HEAD'}>{branch?.replace(/^experiments\//, '') ?? 'Detached HEAD'}</strong>
      <span className="workspace-sha" title={commit}>{commit.slice(0, 8)}</span>
      <span className="workspace-state" data-dirty={dirty}
        title="Tracked changes and untracked files. Ignored files are excluded.">
        {dirty ? 'Modified' : 'Clean'}
      </span>
    </div>
    <div className="workspace-tools">
      <span className="workspace-path" title={path} dir="ltr">{path}</span>
      <button onClick={copyPath} title={path}>{copy === 'copied' ? 'Copied' : 'Copy path'}</button>
      {native && <>
        <a href={'/session-workspace/reveal' + target}>Reveal in Finder</a>
        <a href={'/session-workspace/code' + target}>Open in VS Code</a>
      </>}
    </div>
    {copy === 'manual' && <input aria-label="Workspace path" readOnly value={path} autoFocus onFocus={e => e.currentTarget.select()} />}
  </div>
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
