import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api, toApiError } from './api'
import type { Activity, Graph, TimelineEvent, TimelinePage, TimelineQuery } from './types'
import { fileLink } from './workspace'
import './timeline.css'

const activities: Record<Activity, string> = {
  introduced: 'Experiment introduced', results: 'Results', journal: 'Journal', blog: 'Blog',
  references: 'References', metadata: 'Metadata', code: 'Code', merge: 'Git merge', other: 'Other', boundary: 'History boundary',
}
const statuses: Record<string, string> = { A: 'Added', M: 'Modified', D: 'Deleted', T: 'Type changed' }
const day = new Intl.DateTimeFormat(undefined, {
  year: 'numeric', month: 'long', day: 'numeric', weekday: 'short', timeZone: 'UTC',
})

interface Props {
  repository: string
  graph: Graph
  selection: ReadonlySet<string>
  onInspect: (id: string, commit: string) => void
  onClose: () => void
}

function Changes({ entry, available }: { entry: TimelineEvent; available: boolean }) {
  const { changes, omitted, experiment_id: id, commit } = entry
  const count = changes.length + omitted
  if (entry.activities.includes('boundary')) return <span className="muted">Earlier history unavailable</span>
  if (!count) return <span className="muted">No file changes</span>
  return <details className="timeline-files">
    <summary>{count} changed file{count === 1 ? '' : 's'}</summary>
    <ul>
      {changes.map(({ path, status, readable }) =>
        <li key={path}>
          <span className="muted">{statuses[status] ?? status}</span>
          {!available || !readable ? <code>{path}</code> : path.toLowerCase().endsWith('.pdf')
            ? <a href={api.pdfUrl(id, commit, path)} download>Download {path}</a>
            : <a href={fileLink(id, commit, path)} target="_blank" rel="noopener noreferrer">{path}</a>}
        </li>)}
    </ul>
    {omitted > 0 && <p className="muted">{omitted} paths hidden by safety or display limits.</p>}
  </details>
}

function Feed({ graph, onInspect, query }: Pick<Props, 'graph' | 'onInspect'> & { query: TimelineQuery }) {
  const nodes = useMemo(() => new Map(graph.nodes.map(node => [node.manifest.id, node])), [graph])
  const [initial] = useState(nodes)
  const changed = query.experiments
    ? query.experiments.some(id => initial.get(id)?.commit !== nodes.get(id)?.commit)
    : initial.size !== nodes.size || graph.nodes.some(n => initial.get(n.manifest.id)?.commit !== n.commit)
  const [page, setPage] = useState<TimelinePage>()
  const [cursor, setCursor] = useState<string>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    queueMicrotask(async () => {
      if (signal.aborted) return
      try {
        const result = await api.timeline({ ...query, cursor }, signal)
        if (!signal.aborted) setPage(previous => ({
          ...result, incomplete: result.incomplete || !!previous?.incomplete,
          events: [...(previous?.events ?? []), ...result.events],
        }))
      } catch (reason) {
        if (!signal.aborted) setError(toApiError(reason).message)
      } finally {
        if (!signal.aborted) setLoading(false)
      }
    })
    return () => controller.abort()
  }, [cursor, query])

  return <>
    <div className="timeline-meta" role="status">
      {page && <span>{page.events.length} commit{page.events.length === 1 ? '' : 's'} loaded</span>}
      {loading && <span>Reading Git history…</span>}
      {changed && <span className="timeline-warning">Branch tips changed. Reload for current activity.</span>}
      {page?.incomplete && <span className="timeline-warning">Partial history. Some revisions are unavailable or outside the scan limit.</span>}
    </div>
    {error && <div className="timeline-warning" role="alert">{error}</div>}
    <section className="timeline-feed" aria-label="Commit history" aria-busy={loading}>
      {page?.events.map((entry, index) => {
        const { experiment_id: id, commit, committed_at: time, subject } = entry
        const node = nodes.get(id)
        return <div key={commit}>
          {time.slice(0, 10) !== page.events[index - 1]?.committed_at.slice(0, 10) &&
            <h3>{day.format(new Date(time))}</h3>}
          <article>
            <time dateTime={time} title={time}>{time.slice(11, 19)}</time>
            <div className="timeline-entry">
              <div className="timeline-identity">
                <strong title={node?.branch}>{id}</strong>
                <button disabled={!node} title={'Inspect ' + commit}
                  aria-label={'Inspect ' + id + ' at ' + commit} onClick={() => onInspect(id, commit)}>
                  {commit.slice(0, 10)}
                </button>
                {node?.commit === commit && <small>HEAD</small>}
                {!node && <small>Experiment unavailable</small>}
              </div>
              <p>{subject || '(no commit subject)'}</p>
              <div className="timeline-tags">{entry.activities.map(key =>
                <span data-activity={key} key={key}>{activities[key]}</span>)}</div>
              <Changes entry={entry} available={!!node} />
            </div>
          </article>
        </div>
      })}
      {!loading && !error && page && <>
        {page.events.length === 0 && <p>{page.next_cursor
          ? 'No matches in this part of the history. Continue to older commits.'
          : 'No matching commits in the available history.'}</p>}
        {page.next_cursor && !changed && <button className="timeline-more" onClick={() => {
          setLoading(true)
          setCursor(page.next_cursor!)
        }}>Load older commits</button>}
      </>}
    </section>
  </>
}

export function Timeline({ repository, graph, selection, onInspect, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [version, reload] = useState(0)
  const [scope, setScope] = useState('')
  const [activity, setActivity] = useState<Activity | ''>('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])

  // Depend on selected IDs only. Live graph polling must not reread history.
  const selected = scope === '@selected' ? [...selection].sort().join(',') : ''
  const query = useMemo<TimelineQuery>(() => ({
    experiments: !scope ? undefined : scope === '@selected' ? selected.split(',') : [scope],
    activity: activity || undefined, start: start || undefined, end: end || undefined,
  }), [scope, selected, activity, start, end])
  const missing = scope && scope !== '@selected' && !graph.nodes.some(n => n.manifest.id === scope)
  const invalid = start && end && start > end

  return <dialog className="timeline" ref={dialog} aria-labelledby="timeline-title"
    onCancel={event => { event.preventDefault(); onClose() }} onKeyDown={event => event.stopPropagation()}>
    <header>
      <div>
        <h2 id="timeline-title">Research timeline <span className="muted">/ {repository}</span></h2>
        <p className="muted">Newest first · Commit times in UTC · Select a commit to inspect its revision</p>
      </div>
      <button onClick={() => reload(version + 1)}>Reload</button>
      <button onClick={onClose}>Close</button>
    </header>
    <div className="timeline-filters">
      <label>Experiment / branch
        <select value={scope} onChange={e => setScope(e.target.value)}>
          <option value="">All experiments</option>
          <option value="@selected" disabled={!selection.size}>Selected experiments ({selection.size})</option>
          {missing && <option value={scope}>{scope} (unavailable)</option>}
          {graph.nodes.map(({ branch, manifest }) =>
            <option key={manifest.id} value={manifest.id}>{branch} · {manifest.title}</option>)}
        </select>
      </label>
      <label>Activity
        <select value={activity} onChange={e => setActivity(e.target.value as Activity | '')}>
          <option value="">All activities</option>
          {Object.entries(activities).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
        </select>
      </label>
      <label>From<input type="date" value={start} onChange={e => setStart(e.target.value)} /></label>
      <label>Through<input type="date" value={end} onChange={e => setEnd(e.target.value)} /></label>
      <button onClick={() => { setScope(''); setActivity(''); setStart(''); setEnd('') }}>Reset</button>
    </div>
    {invalid ? <p role="alert" className="timeline-warning">Choose an end date on or after the start date.</p>
      : missing || (scope === '@selected' && !selection.size)
        ? <p className="timeline-warning">This selection is no longer available. Choose another branch.</p>
        : <Feed key={JSON.stringify([version, query])} graph={graph} onInspect={onInspect} query={query} />}
  </dialog>
}
