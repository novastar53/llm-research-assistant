import { useEffect, useState } from 'react'
import { sessionApi, type CleanupPlan, type Session, type SessionWorkspace } from './sessions'
import { route } from './workspace'

// Skip a scan if the component has already unmounted, including Strict Mode remounts.
function scan<T>(load: (signal: AbortSignal) => Promise<T>, receive: (value: T) => void, fail: () => void) {
  const controller = new AbortController()
  const { signal } = controller
  queueMicrotask(() => {
    if (signal.aborted) return
    void load(signal).then(value => { if (!signal.aborted) receive(value) })
      .catch(() => { if (!signal.aborted) fail() })
  })
  return () => controller.abort()
}

function Checkout({ plan }: { plan: CleanupPlan }) {
  return <>
    <div className="workspace-facts">
      <strong>{plan.branch ?? (plan.commit ? 'Detached HEAD' : 'Missing checkout')}</strong>
      {plan.commit && <span className="workspace-sha" title={plan.commit}>{plan.commit.slice(0, 8)}</span>}
      <span className="workspace-kind">{plan.blocked || !plan.token ? 'Protected' : plan.kind === 'unclaimed' ? 'Review before removal' : 'Eligible for removal'}</span>
    </div>
    <code>{plan.path}</code>
    {plan.kind === 'unclaimed' && <small>{plan.activity === 'in_use' ? 'Local activity detected' : plan.activity === 'unknown' ? 'Local activity unknown' : 'No local activity detected'}</small>}
    {plan.blocked && <p className="workspace-warning">{plan.blocked}</p>}
  </>
}

export function CloseOptions({ item, workspace, disabled, close, cancel }: {
  item: Session
  workspace?: SessionWorkspace
  disabled: boolean
  close: (token?: string) => void
  cancel: () => void
}) {
  const managed = workspace?.kind === 'managed' || workspace?.kind === 'snapshot'
  const [plan, setPlan] = useState<CleanupPlan>()
  const [error, setError] = useState('')
  useEffect(() => {
    if (!managed) return
    return scan(signal => sessionApi.previewClose(item, signal), result => {
      if (result.session === item.id) setPlan(result)
      else setError('Session changed. Refresh status.')
    }, () => setError('Cleanup unavailable. You can still keep the workspace.'))
  }, [item, managed])

  return <>
    <p>Close “{item.name}” and delete its saved selection? Branches, commits and runs are kept.</p>
    {managed && (plan ? <Checkout plan={plan} /> : <p role="status">{error || 'Checking for local files and unsaved commits…'}</p>)}
    {!managed && <p>The checkout and its files will stay in place.</p>}
    <div className="session-controls">
      <button disabled={disabled} onClick={() => close()}>{managed ? 'Close and keep workspace' : 'Confirm close'}</button>
      {managed && plan?.token && !plan.blocked &&
        <button className="remove-workspace" disabled={disabled} onClick={() => close(plan.token)}>Close and remove workspace</button>}
      <button disabled={disabled} onClick={cancel}>Cancel</button>
    </div>
  </>
}

export function UnusedWorkspaces({ disabled, setWorking, initialIncludeUnclaimed = false }: {
  disabled: boolean
  setWorking: (working: boolean) => void
  initialIncludeUnclaimed?: boolean
}) {
  const [plans, setPlans] = useState<CleanupPlan[]>()
  const [includeUnclaimed, setIncludeUnclaimed] = useState(initialIncludeUnclaimed)
  const [confirm, setConfirm] = useState<string>()
  const [selected, setSelected] = useState<string[]>([])
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  useEffect(() => {
    return scan(signal => includeUnclaimed ? sessionApi.unused(signal, true) : sessionApi.unused(signal), setPlans,
      () => setError('Could not verify workspaces. Check the repository and refresh status.'))
  }, [includeUnclaimed])

  const eligible = plans?.filter(plan => plan.kind === 'unclaimed' && plan.token && !plan.blocked) ?? []
  const chosen = eligible.filter(plan => selected.includes(plan.path))

  async function remove(items: CleanupPlan[]) {
    if (disabled || !items.length || items.some(plan => !plan.token || plan.blocked)) return
    setWorking(true)
    setMessage('')
    setError('')
    let removed = 0
    try {
      for (const plan of items) {
        if (plan.kind === 'unclaimed') await sessionApi.removeUnclaimed(plan.path, plan.token!)
        else if (plan.session) await sessionApi.remove(plan.session, plan.token!)
        else throw new Error('Invalid workspace preview.')
        removed++
        setPlans(rows => rows?.filter(row => row.token !== plan.token))
      }
      setMessage(items.length === 1 && items[0].session
        ? 'Removed the worktree for ' + items[0].session.slice(0, 8) + '. Branches and commits were kept.'
        : 'Removed ' + removed + ' worktree(s). Branches and commits were kept.')
    } catch (err) {
      const reason = err instanceof Error ? err.message : 'Could not remove this workspace.'
      setPlans(undefined)
      setError((removed ? 'Removed ' + removed + ' before stopping. ' : '') + reason + ' Refresh status to check again.')
    } finally {
      setWorking(false)
      setConfirm(undefined)
      setSelected([])
    }
  }

  return <div className="session-list">
    <h3>Unused workspaces{route.alias && ' · ' + route.alias}</h3>
    <p>Managed worktrees are checked by default. Open sessions and primary checkouts stay in place.</p>
    <label><input type="checkbox" checked={includeUnclaimed} disabled={disabled} onChange={event => {
      setPlans(undefined); setConfirm(undefined); setSelected([]); setError(''); setMessage('')
      setIncludeUnclaimed(event.target.checked)
    }} /> Include unclaimed worktrees</label>
    {includeUnclaimed && <p className="workspace-warning">Local activity checks cannot identify every idle or unregistered Codex/Claude conversation. Confirm no agent, editor or job needs each checkout before removal.</p>}
    {error && <div role="alert">{error}</div>}
    {message && <p role="status">{message}</p>}
    {!plans && !error && <p role="status">Checking workspace files and Git history…</p>}
    {plans?.length === 0 && <p>No unused workspaces.</p>}
    {eligible.length > 0 && <div className="session-controls">
      {confirm === 'batch' ? <>
        <p>Confirm that none of the {chosen.length} selected checkouts are needed by any agent, editor or job. Removal stops on the first failed check.</p>
        <button className="remove-workspace" disabled={disabled || !chosen.length} onClick={() => void remove(chosen)}>Confirm selected removal</button>
        <button disabled={disabled} onClick={() => setConfirm(undefined)}>Cancel</button>
      </> : <>
        <button disabled={disabled || !!confirm} onClick={() => setSelected(eligible.map(plan => plan.path))}>Select all eligible unclaimed</button>
        <button disabled={disabled || !!confirm || !chosen.length} onClick={() => setConfirm('batch')}>Remove selected ({chosen.length})…</button>
      </>}
    </div>}
    {plans?.map(plan => <section className="session-item" key={plan.path} aria-label={'Workspace ' + (plan.session ?? plan.path)}>
      <Checkout plan={plan} />
      {plan.session ? <small title={plan.session}>Session {plan.session.slice(0, 8)}</small> : <small>Unclaimed linked checkout</small>}
      {plan.token && !plan.blocked && <div className="session-controls">
        {plan.kind === 'unclaimed' && <label><input type="checkbox" checked={selected.includes(plan.path)} disabled={disabled || !!confirm} onChange={event => {
          setSelected(items => event.target.checked ? [...items, plan.path] : items.filter(path => path !== plan.path))
        }} /> Select for removal</label>}
        {confirm === plan.token ? <>
          <p>Remove this local worktree? Branches and commits will be kept.</p>
          {plan.kind === 'unclaimed' && <p>Confirm no agent, editor or job needs this checkout.</p>}
          <button className="remove-workspace" disabled={disabled} onClick={() => void remove([plan])}>Confirm removal</button>
          <button disabled={disabled} onClick={() => setConfirm(undefined)}>Cancel</button>
        </> : <button disabled={disabled || !!confirm} onClick={() => setConfirm(plan.token)}>Remove workspace…</button>}
      </div>}
    </section>)}
  </div>
}
