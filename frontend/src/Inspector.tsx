import { useEffect, useState } from 'react'

import { Runs } from './Runs'
import { StatusLabel } from './Filters'
import { api, isAbortError } from './api'
import type { Revision } from './state'
import type { ApiError, Experiment, ExperimentCommit, ExperimentManifest, Graph } from './types'

function shortCommit(commit: string): string {
  return commit.slice(0, 12)
}

interface InspectorProps {
  pauseRuns?: boolean
  graph: Graph
  node: Experiment
  revision: Revision
  onSelectExperiment: (id: string) => void
  onSelectParent: (id: string, pinnedCommit: string) => void
  onReturnToHead: () => void
  onClose: () => void
}

/**
 * Selected-experiment details. At HEAD the manifest comes from the graph;
 * at a pinned revision it is fetched from the pinned experiment.json text
 * endpoint and validated/displayed as the historical manifest.
 */
export function Inspector({
  graph,
  pauseRuns,
  node,
  revision,
  onSelectExperiment,
  onSelectParent,
  onReturnToHead,
  onClose,
}: InspectorProps) {
  const pinnedCommit = revision.kind === 'pinned' ? revision.commit : null
  const [history, setHistory] = useState<ExperimentCommit[] | null>(null)
  const [historyFailed, setHistoryFailed] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    api.commits(node.manifest.id, controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) setHistory(items)
      })
      .catch(() => {
        if (!controller.signal.aborted) setHistoryFailed(true)
      })
    return () => controller.abort()
  }, [node.manifest.id, node.commit])

  const [historicalManifest, setHistoricalManifest] = useState<ExperimentManifest | null>(null)
  const [manifestError, setManifestError] = useState<ApiError | null>(null)

  useEffect(() => {
    if (!pinnedCommit) return
    const controller = new AbortController()
    setHistoricalManifest(null)
    setManifestError(null)
    api
      .file(node.manifest.id, 'experiment.json', pinnedCommit, controller.signal)
      .then((text) => {
        if (!controller.signal.aborted) setHistoricalManifest(JSON.parse(text.content))
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && !isAbortError(error)) {
          setManifestError(
            error instanceof Error
              ? { code: 'invalid_manifest', message: error.message }
              : { code: 'invalid_manifest', message: String(error) },
          )
        }
      })
    return () => controller.abort()
  }, [node.manifest.id, pinnedCommit])

  const manifest = pinnedCommit ? historicalManifest : node.manifest
  const children = graph.edges.filter((edge) => edge.source === node.manifest.id)
  const parents = manifest?.parents ?? []

  return (
    <section className="inspector">
      <header className="inspector__header">
        <button className="inspector__close" title="Close inspector" onClick={onClose}>
          ×
        </button>
        <h2>{manifest?.title ?? node.manifest.title}</h2>
        <div className="inspector__meta">
          <span className="mono">{node.manifest.id}</span>
          {pinnedCommit ? (
            <span className="badge badge--pinned">
              historical revision <span className="mono">{shortCommit(pinnedCommit)}</span>
            </span>
          ) : (
            <span className="badge">HEAD</span>
          )}
        </div>
        <div className="inspector__meta mono">
          {node.branch} @ {shortCommit(pinnedCommit ?? node.commit)}
        </div>
        {manifest && <div className="experiment-progress">
          <StatusLabel status={manifest.status ?? 'unspecified'} />
          {manifest.tags?.map((tag, i) => <span className="badge" key={i}>{tag}</span>)}
        </div>}
        <label className="commit-picker">
          Commit
          <select
            value={pinnedCommit ?? ''}
            disabled={!history?.length || history[0].commit !== node.commit}
            onChange={(event) => {
              const commit = event.target.value
              if (commit) onSelectParent(node.manifest.id, commit)
              else onReturnToHead()
            }}
          >
            {!history || history[0]?.commit !== node.commit ? (
              <option value={pinnedCommit ?? ''}>
                {historyFailed ? 'History unavailable' : history ? 'Refresh graph to load history' : 'Loading…'}
              </option>
            ) : (
              <>
                {pinnedCommit && (pinnedCommit === node.commit ||
                  !history.some((item) => item.commit === pinnedCommit)) && (
                  <option value={pinnedCommit}>Pinned · {shortCommit(pinnedCommit)}</option>
                )}
                {history.map(({ commit, committed_at, subject }, index) => (
                  <option key={commit} value={index === 0 ? '' : commit}>
                    {index === 0 ? 'HEAD · ' : ''}{new Date(committed_at).toLocaleString()} · {commit.slice(0, 8)} · {subject}
                  </option>
                ))}
              </>
            )}
          </select>
        </label>
      </header>

      {pinnedCommit && (
        <div className="pin-banner">
          <span>
            Viewing a pinned revision. The graph always shows current
            branch heads.
          </span>
          <button onClick={onReturnToHead}>Return to HEAD</button>
        </div>
      )}
      {manifestError && (
        <p className="error">
          Could not load the historical manifest: [{manifestError.code}] {manifestError.message}
        </p>
      )}

      <p className="inspector__description">{manifest?.description || '(no description)'}</p>

      {graph.monitor_runs && (
        <Runs paused={pauseRuns} key={node.manifest.id} id={node.manifest.id} commit={pinnedCommit ?? node.commit}
          onInspect={source => onSelectParent(node.manifest.id, source)} />
      )}

      <div className="inspector__relations">
        <div>
          <h3>Parents</h3>
          {manifest && parents.length === 0 && <p className="muted">root experiment</p>}
          <ul>
            {parents.map((edge) => (
              <li key={edge.id}>
                <button
                  className="link-button"
                  title={`select ${edge.id} at pinned revision ${edge.commit}`}
                  onClick={() => onSelectParent(edge.id, edge.commit)}
                >
                  {edge.id}
                </button>
                <span className="muted"> ({edge.relationship})</span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <h3>Children</h3>
          {children.length === 0 && <p className="muted">none</p>}
          <ul>
            {children.map((edge) => (
              <li key={edge.target}>
                <button className="link-button" onClick={() => onSelectExperiment(edge.target)}>
                  {edge.target}
                </button>
                <span className="muted"> ({edge.relationship})</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  )
}
