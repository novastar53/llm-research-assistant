import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react'

import { api, isAbortError, toApiError } from './api'
import { ChatPanel } from './ChatPanel'
import { defaults, matchesFor, Progress } from './Filters'
import { FileSearch, loadTarget } from './FileSearch'
import { FilePanel } from './FilePanel'
import { GraphPane } from './GraphPane'
import { ContextBar } from './ContextBar'
import { Reader, type ReaderSession } from './Reader'
import { Inspector } from './Inspector'
import { useLive } from './live'
import { reducer } from './state'
import { experimentLink, parseFileTarget, resolvePin, restoreSession, root, route, sessionKey } from './workspace'

const DEFAULT_SIDE_WIDTH = 420
const MIN_SIDE_WIDTH = 280

type Theme = 'dark' | 'light'

export default function App() {
  const [reader, setReader] = useState<(ReaderSession & { requestId?: number }) | null>(null)
  const [finding, setFinding] = useState(false)
  const [fileMatches, setFileMatches] = useState<string[] | null>(null)
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setFinding(true)
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  const [saved] = useState(restoreSession)
  const [state, dispatch] = useReducer(reducer, saved.state)
  const [repositories, setRepositories] = useState<string[]>([])
  const [linkError, setLinkError] = useState('')
  const [copyError, setCopyError] = useState('')
  const [copied, setCopied] = useState('')
  const opened = useRef(false)
  const [refreshing, setRefreshing] = useState(true)
  const [sideWidth, setSideWidth] = useState(DEFAULT_SIDE_WIDTH)
  const [chatOpen, setChatOpen] = useState(false)
  const [search, setSearch] = useState(saved.search)
  const [theme, setTheme] = useState<Theme>(
    () => (document.documentElement.dataset.theme as Theme) || 'dark',
  )
  const dragging = useRef(false)

  const toggleTheme = useCallback(() => {
    setTheme((current) => {
      const next: Theme = current === 'dark' ? 'light' : 'dark'
      document.documentElement.dataset.theme = next
      try {
        localStorage.setItem('theme', next)
      } catch {
        // private browsing etc.: theme just won't persist
      }
      return next
    })
  }, [])

  const startResize = useCallback((event: React.MouseEvent) => {
    event.preventDefault()
    dragging.current = true
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    const onMove = (move: MouseEvent) => {
      if (!dragging.current) return
      const width = window.innerWidth - move.clientX
      setSideWidth(
        Math.min(Math.max(width, MIN_SIDE_WIDTH), Math.round(window.innerWidth * 0.75)),
      )
    }
    const onUp = () => {
      dragging.current = false
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
    }
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
  }, [])

  const loadGraph = useCallback(async (signal?: AbortSignal) => {
    try {
      const graph = await api.graph(signal)
      if (signal?.aborted) return
      dispatch({ type: 'graph_loaded', graph })
      if (!opened.current && route.experiment) {
        const id = route.experiment
        try {
          if (!graph.nodes.some(node => node.manifest.id === id)) throw new Error('Unknown experiment.')
          const target = parseFileTarget(new URL(window.location.href))
          if (target) {
            const file = await loadTarget(target, signal)
            if (signal?.aborted) return
            dispatch({ type: 'select_pinned', id, commit: file.listing.commit })
            setReader({ ...file, repository: route.alias || graph.repository || 'Repository' })
          } else if (route.commit !== null) {
            const commit = resolvePin(route.commit, await api.commits(id, signal))
            if (signal?.aborted) return
            dispatch({ type: 'select_pinned', id, commit })
          } else {
            dispatch({ type: 'select', id })
          }
        } catch (error) {
          if (signal?.aborted) return
          setLinkError(toApiError(error).message)
        }
        opened.current = true
      }
    } catch (error: unknown) {
      if (!isAbortError(error)) dispatch({ type: 'graph_failed', error: toApiError(error) })
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void api.repositories(controller.signal).then(names => {
      if (controller.signal.aborted) return
      if (names.length && !route.alias) {
        window.location.replace('/repos/' + names[0])
        return
      }
      setRepositories(names)
    }).catch(() => { /* A single-repository server can still serve the graph. */ })
    void loadGraph(controller.signal).finally(() => {
      if (!controller.signal.aborted) setRefreshing(false)
    })
    return () => controller.abort()
  }, [loadGraph])

  const onRefresh = useCallback(() => {
    setRefreshing(true)
    const controller = new AbortController()
    void loadGraph(controller.signal).finally(() => setRefreshing(false))
    return () => controller.abort()
  }, [loadGraph])

  const { live, setLive, offline, syncError } = useLive(state, onRefresh, refreshing || reader !== null)
  const selected = state.graph?.nodes.find((node) => node.manifest.id === state.selectedId)
  const included = useMemo(() => new Set(state.selection.keys()), [state.selection])
  const normalizedSearch = search.trim().toLocaleLowerCase()
  const [filters, setFilters] = useState(saved.filters)
  const pin = state.revision.kind === 'pinned' ? state.revision.commit : selected?.commit
  const link = selected && pin ? experimentLink(selected.manifest.id, pin) : ''
  useEffect(() => {
    if (!state.graph || !route.alias) return
    try {
      sessionStorage.setItem(sessionKey, JSON.stringify({
        selection: [...state.selection], selectedId: state.selectedId, search, filters,
      }))
    } catch { /* Storage is optional. */ }
  }, [state.graph, state.selection, state.selectedId, filters, search])

  useEffect(() => {
    if (opened.current && !linkError && route.experiment && !reader) {
      history.replaceState(null, '', link || root || '/')
    }
  }, [link, linkError, reader])

  const active = fileMatches !== null || Boolean(normalizedSearch) || Object.values(filters).some(Boolean)
  const searchMatches = useMemo(() => {
    if (!state.graph || !active) return new Set<string>()
    const matches = matchesFor(state.graph, filters, normalizedSearch)
    return fileMatches ? new Set(fileMatches.filter(id => matches.has(id))) : matches
  }, [state.graph, active, filters, normalizedSearch, fileMatches])

  return (
    <div className="app">
      <header className="app__header">
        <h1>
          Research Explorer
          {repositories.length ? (
            <select aria-label="Research repository" className="repository-picker" value={route.alias}
              onChange={event => window.location.assign('/repos/' + event.target.value)}>
              {repositories.map(name => <option key={name} value={name}>{name}</option>)}
            </select>
          ) : state.graph?.repository && (
            <span className="repository-name" title={state.graph.repository}>
              {state.graph.repository}
            </span>
          )}
        </h1>
        <div className="app__header-actions">
          <label className="search-box">
            <span className="search-box__label">Search experiments</span>
            <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search experiments…" aria-label="Search experiments" />
          </label>
          <button aria-keyshortcuts="Meta+k Control+k" onClick={() => setFinding(true)}
            title="Search committed experiment files (⌘K / Ctrl+K)">Search files</button>
          {fileMatches && <button onClick={() => setFileMatches(null)}>Clear file matches ×</button>}
          <label title="Check local experiment branches every five seconds">
            <input type="checkbox" checked={live} onChange={e => setLive(e.target.checked)} />
            Live updates
          </label>
          {state.stale && <span className="badge badge--stale">stale (refresh failed)</span>}
          <button
            onClick={() => setChatOpen((open) => !open)}
            aria-expanded={chatOpen}
            title="Toggle the read-only research copilot"
          >
            {chatOpen ? 'Hide Copilot' : 'Copilot'}
          </button>
          <button onClick={toggleTheme}>{theme === 'dark' ? 'Light mode' : 'Dark mode'}</button>
          <button onClick={onRefresh} disabled={refreshing}>
            {refreshing ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>
      {live && offline && <div role="status">Live updates unavailable. Retrying…</div>}
      {syncError && <div role="status">Agent selection out of sync. Retrying…</div>}
      {linkError && <div role="alert" className="error">
        Cannot open experiment link. {linkError} <a href={root || '/'}>Open repository</a>
      </div>}
      {state.graph && state.graph.nodes.length > 0 && (
        <Progress graph={state.graph} filters={filters} change={setFilters}
          active={active} count={searchMatches.size}
          reset={() => { setFilters(defaults); setSearch(''); setFileMatches(null) }} />
      )}
      {state.graph && (
        <ContextBar graph={state.graph} selection={state.selection}
          active={state.selectedId} dispatch={dispatch} />
      )}

      {state.error && !state.stale && (
        <div className="app__error" role="alert">
          <h2>{state.error.code === 'invalid_graph' ? 'Invalid experiment graph' : 'Error'}</h2>
          <p>
            [{state.error.code}] {state.error.message}
          </p>
          {state.error.code === 'invalid_graph' && (
            <p className="muted">
              Repair the repository with ordinary Git (fix or delete the offending
              experiments/* branch), then refresh.
            </p>
          )}
        </div>
      )}

      {state.graph && state.graph.nodes.length === 0 && !state.error && (
        <div className="app__empty">
          <h2>No experiments yet</h2>
          <p>
            This repository has no <span className="mono">experiments/*</span> branches. Create
            one with the CLI, e.g.{' '}
            <span className="mono">scientist --repo . create baseline --title Baseline --base main</span>
            , then refresh.
          </p>
        </div>
      )}

      {state.graph && state.graph.nodes.length > 0 && (
        <main className="app__main">
          <GraphPane
            key={state.graph.github_url ?? state.graph.repository}
            graph={state.graph}
            selectedId={state.selectedId}
            theme={theme}
            searchMatches={searchMatches}
            hasSearch={active}
            included={included}
            onTraverse={(ids, focus) => dispatch({ type: 'traverse', ids, focus })}
            onSelect={(id, toggle) => dispatch({ type: toggle ? 'toggle' : 'select', id })}
          />
          {selected && (
            <>
              <div
                className="app__divider"
                role="separator"
                aria-orientation="vertical"
                title="Drag to resize; double-click to reset"
                onMouseDown={startResize}
                onDoubleClick={() => setSideWidth(DEFAULT_SIDE_WIDTH)}
              />
              <div
                className="app__side"
                style={{ '--side-width': `${sideWidth}px` } as React.CSSProperties}
              >
                <button className="copy-experiment" onClick={async () => {
                  const url = new URL(link, window.location.origin).href
                  try {
                    await navigator.clipboard.writeText(url)
                    setCopied(link)
                    setCopyError('')
                  } catch {
                    setCopyError(link)
                  }
                }}>{copied === link ? 'Link copied' : 'Copy experiment link'}</button>
                {copyError === link && <input readOnly aria-label="Experiment link"
                  value={new URL(link, window.location.origin).href} onFocus={e => e.target.select()} />}
                <Inspector
                  key={`inspector:${selected.manifest.id}:${selected.commit}`}
                  graph={state.graph}
                  node={selected}
                  revision={state.revision}
                  onSelectExperiment={(id) => dispatch({ type: 'select', id })}
                  onSelectParent={(id, commit) => dispatch({ type: 'select_pinned', id, commit })}
                  onReturnToHead={() => dispatch({ type: 'return_to_head' })}
                  onClose={() => dispatch({ type: 'deselect' })}
                />
                <FilePanel
                  key={`files:${selected.manifest.id}:${pin}`}
                  experimentId={selected.manifest.id}
                  revision={{ kind: 'pinned', commit: pin! }}
                  onRead={(listing, path) => setReader({
                    experimentId: selected.manifest.id, listing, path,
                    repository: route.alias || state.graph?.repository || 'Repository',
                  })}
                  requestedFile={state.requestedFile}
                />
              </div>
            </>
          )}
          {chatOpen && (
            <ChatPanel
              graph={state.graph}
              selectedId={state.selectedId}
              revision={state.revision}
              onOpenSource={(source) =>
                dispatch({
                  type: 'open_source',
                  id: source.experiment_id,
                  commit: source.commit,
                  path: source.path,
                })
              }
              onClose={() => setChatOpen(false)}
            />
          )}
        </main>
      )}
      {reader && <Reader key={reader.requestId}
        session={reader} onClose={() => setReader(null)} />}
      <FileSearch open={finding} onClose={() => setFinding(false)} onMatches={setFileMatches}
        onGraph={() => { setFinding(false); setReader(null) }}
        onRead={file => {
          dispatch({ type: 'select_pinned', id: file.experimentId, commit: file.listing.commit })
          setFinding(false)
          // Even the same hit must reopen its source after tab or Markdown mode changes.
          setReader(previous => ({
            ...file,
            requestId: (previous?.requestId ?? 0) + 1,
            repository: route.alias || state.graph?.repository || 'Repository',
          }))
        }} />
    </div>
  )
}
