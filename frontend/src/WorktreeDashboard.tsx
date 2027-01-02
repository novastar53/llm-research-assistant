import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { sessionApi, type BranchWorkspace } from './sessions'
import { UnusedWorkspaces } from './WorkspaceCleanup'
import './sessions.css'

const labels = {
  available: 'Available',
  occupied: 'Agent attached',
  reserved: 'Reserved',
  not_created: 'Not created',
  blocked: 'Needs review',
}

export function WorktreeDashboard({ alias, repository, onInspect, onSessions, onClose }: {
  alias: string
  repository: string
  onInspect: (id: string) => void
  onSessions: () => void
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [rows, setRows] = useState<BranchWorkspace[]>()
  const [error, setError] = useState('')
  const [generation, setGeneration] = useState(0)
  const [cleanup, setCleanup] = useState(false)
  const [working, setWorking] = useState(false)
  const [filter, setFilter] = useState<'all' | BranchWorkspace['state']>('all')
  const [query, setQuery] = useState('')
  useLayoutEffect(() => {
    const panel = dialog.current!
    panel.showModal()
    return () => panel.close()
  }, [])
  useEffect(() => {
    if (cleanup) return
    const controller = new AbortController()
    setRows(undefined)
    setError('')
    queueMicrotask(() => {
      if (controller.signal.aborted) return
      void sessionApi.branches(alias, controller.signal).then(result => {
        if (!controller.signal.aborted) setRows(result)
      }).catch(err => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Unable to verify worktrees.')
      })
    })
    return () => controller.abort()
  }, [alias, cleanup, generation])
  const visible = rows?.filter(row => (filter === 'all' || row.state === filter) &&
    (row.experiment + ' ' + row.title + ' ' + row.paths.join(' ')).toLowerCase().includes(query.toLowerCase()))
  return <dialog className="sessions" ref={dialog} aria-labelledby="worktrees-title"
    onKeyDown={event => event.stopPropagation()}
    onCancel={event => { event.preventDefault(); if (!working) onClose() }}>
    <header>
      <div><h2 id="worktrees-title">Worktrees · {repository}</h2>
        <p>One writable checkout and one session owner per experiment branch.</p></div>
      <button disabled={working} onClick={() => setGeneration(value => value + 1)}>Refresh status</button>
      <button disabled={working} aria-label="Dismiss worktrees" onClick={onClose}>×</button>
    </header>
    <div className="session-toolbar">
      <button disabled={working} onClick={() => setCleanup(value => !value)}>{cleanup ? '← Worktrees' : 'Unused workspaces'}</button>
      {!cleanup && <>
        <input aria-label="Filter worktrees" placeholder="Find experiment or path" value={query} onChange={e => setQuery(e.target.value)} />
        <select aria-label="Availability" value={filter} onChange={e => setFilter(e.target.value as typeof filter)}>
          <option value="all">All statuses</option>
          {Object.entries(labels).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
        </select>
        {rows && <span>{rows.filter(row => row.state === 'available').length} available · {rows.length} experiments</span>}
      </>}
    </div>
    {cleanup ? <UnusedWorkspaces key={generation} disabled={working} setWorking={setWorking} initialIncludeUnclaimed /> :
      <div className="session-list">
        <p>Open in Agent reuses an available checkout or creates one. A saved session retains its reservation until closed. Idle unregistered agents may not be detected.</p>
        {error && <p role="alert">{error}</p>}
        {!rows && !error && <p role="status">Checking Git worktrees and session ownership…</p>}
        {visible?.length === 0 && <p>No matching experiments.</p>}
        {visible?.map(row => <section className="session-item" key={row.experiment} aria-label={row.experiment}>
          <div className="workspace-facts">
            <strong>{row.experiment}</strong>
            <span className="workspace-sha" title={row.commit}>{row.commit.slice(0, 8)}</span>
            <span className="workspace-kind">{labels[row.state]}</span>
          </div>
          {row.title !== row.experiment && <p>{row.title}</p>}
          {row.paths.map(path => <code key={path}>{path}</code>)}
          {row.reason && <p className="workspace-warning">{row.reason}</p>}
          {row.activity === 'unknown' && <small>Local process activity unknown.</small>}
          {row.dirty && <small>Local metadata or cache files retained.</small>}
          {row.session && <p>{row.session.name} · {row.session.id.slice(0, 8)}
            {row.session.ownership?.agent && ' · ' + row.session.ownership.agent}</p>}
          <div className="session-controls">
            <button onClick={() => onInspect(row.experiment)}>Inspect experiment</button>
            {row.session && <button onClick={onSessions}>Manage sessions</button>}
            {row.state === 'reserved' && row.session && window.explorerNativeAttach &&
              <a href={'/attach-session/' + row.session.id}>Attach agent…</a>}
          </div>
        </section>)}
      </div>}
  </dialog>
}
