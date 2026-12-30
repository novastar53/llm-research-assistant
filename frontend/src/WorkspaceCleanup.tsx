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
      <span className="workspace-kind">{plan.blocked || !plan.token ? 'Protected' : 'Eligible for removal'}</span>
    </div>
    <code>{plan.path}</code>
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

export function UnusedWorkspaces({ disabled, setWorking }: {
  disabled: boolean
  setWorking: (working: boolean) => void
}) {
  const [plans, setPlans] = useState<CleanupPlan[]>()
  const [confirm, setConfirm] = useState<string>()
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  useEffect(() => {
    return scan(sessionApi.unused, setPlans,
      () => setError('Could not verify workspaces. Check the repository and refresh status.'))
  }, [])

  async function remove(plan: CleanupPlan) {
    if (disabled || !plan.token || plan.blocked || confirm !== plan.token) return
    setWorking(true)
    setMessage('')
    setError('')
    try {
      await sessionApi.remove(plan.session, plan.token)
      setPlans(rows => rows?.filter(row => row.token !== plan.token))
      setMessage('Removed the worktree for ' + plan.session.slice(0, 8) + '. Branches and commits were kept.')
    } catch (err) {
      const reason = err instanceof Error ? err.message : 'Could not remove this workspace.'
      setPlans(undefined)
      setError(reason + ' Refresh status to check again.')
    } finally {
      setWorking(false)
      setConfirm(undefined)
    }
  }

  return <div className="session-list">
    <h3>Unused workspaces{route.alias && ' · ' + route.alias}</h3>
    <p>Only managed worktrees in this repository are checked. Open sessions and existing checkouts stay in place.</p>
    {error && <div role="alert">{error}</div>}
    {message && <p role="status">{message}</p>}
    {!plans && !error && <p role="status">Checking workspace files and Git history…</p>}
    {plans?.length === 0 && <p>No unused workspaces.</p>}
    {plans?.map(plan => <section className="session-item" key={plan.path} aria-label={'Workspace ' + plan.session}>
      <Checkout plan={plan} />
      <small title={plan.session}>Session {plan.session.slice(0, 8)}</small>
      {plan.token && !plan.blocked && <div className="session-controls">
        {confirm === plan.token ? <>
          <p>Remove this local worktree? Branches and commits will be kept.</p>
          <button className="remove-workspace" disabled={disabled} onClick={() => void remove(plan)}>Confirm removal</button>
          <button disabled={disabled} onClick={() => setConfirm(undefined)}>Cancel</button>
        </> : <button disabled={disabled} onClick={() => setConfirm(plan.token)}>Remove workspace…</button>}
      </div>}
    </section>)}
  </div>
}
