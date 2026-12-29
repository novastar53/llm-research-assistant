import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'

import { flushSync } from 'react-dom'
import { clearTransfer, pendingSession, sessionApi, SessionPicker, transfer, type Research, type Session } from './sessions'
import { useAgent, type GraphNavigation, type Navigation } from './agent'
import { traversalOptions } from './traversal'
import { api, isAbortError, toApiError } from './api'
import { defaults, Progress } from './Filters'
import { ExplorerSearch, loadTarget } from './FileSearch'
import { FilePanel } from './FilePanel'
import { RepositoryPicker, useCanvas } from './SharedCanvas'
import { GraphPane } from './GraphPane'
import { ActiveExcerpt } from './resultEvidence'
import { EvidenceBar, type Evidence } from './evidence'
import { ComparisonList, PinButton, useComparison, type ReadTarget } from './Comparison'
import { ContextBar } from './ContextBar'
import type { ReaderSession } from './Reader'
import { runIndicators } from './runIndicators'
import { useRunMonitor } from './Runs'
import { Inspector } from './Inspector'
import type { GraphMode } from './literatureGraph'
import { useLiterature } from './useLiterature'
import type { ExperimentManifest, Paper } from './types'
import { graphIndex } from './graphIndex'
import { changed, publishSelection, snapshot, useLive } from './live'
import { useExplorerSearch } from './search'
import { reducer } from './state'
import { experimentLink, parseFileTarget, resolvePin, restoreSession, root, route, sessionKey } from './workspace'
import { deferred } from './deferred'

const loadReader = () => import('./Reader').then(m => m.Reader)
const LazyReader = deferred('reader', loadReader)
const RunDashboard = deferred('runs', () => import('./RunDashboard').then(m => m.RunDashboard))
const HealthDashboard = deferred('health dashboard', () => import('./HealthDashboard').then(m => m.HealthDashboard))
const Timeline = deferred('timeline', () => import('./Timeline').then(m => m.Timeline))
const Literature = deferred('literature', () => import('./Literature').then(m => m.Literature))

const DEFAULT_SIDE_WIDTH = 420
const MIN_SIDE_WIDTH = 280

type Theme = 'dark' | 'light'
type ActiveReader = ReaderSession & { requestId?: number; view?: typeof LazyReader }

// Keep newly chosen tips pinned through live refreshes in a research session.
function sessionReducer(state: Parameters<typeof reducer>[0], action: Parameters<typeof reducer>[1]) {
  const next = reducer(state, action)
  // A deleted branch must invalidate its pin, never silently narrow a comparison.
  if (action.type === 'graph_loaded' && next.selection.size < state.selection.size) {
    return { ...next, selection: state.selection, selectedId: state.selectedId, revision: state.revision }
  }
  if (!next.graph || ![...next.selection.values()].some(r => r.kind === 'head')) return next
  return reducer(next, { type: 'restore', experiments: snapshot(next), focus: next.selectedId })
}

export default function App() {
  const [reader, setReader] = useState<ActiveReader | null>(null)
  const Reader = reader?.view ?? LazyReader
  const [saved] = useState(restoreSession)
  const [session, setSession] = useState<Session>()
  const [state, apply] = useReducer(session ? sessionReducer : reducer, saved.state)
  const [pending] = useState(pendingSession)
  const [connecting, setConnecting] = useState(Boolean(pending))
  const [sessionError, setSessionError] = useState('')
  const independent = useRef<Research | null>(null)
  // Preserve the exact pins on the first agent move, through the entire tour.
  const [anchor, setAnchor] = useState<Research | null>(null)
  const [evidence, setEvidence] = useState<(Evidence & { restored?: boolean }) | null>(null)
  const generation = useRef(0)
  const dispatch = useCallback((action: Parameters<typeof reducer>[1]) => {
    if (action.type !== 'graph_loaded' && action.type !== 'graph_failed') {
      generation.current++
      setAnchor(null)
      setEvidence(previous => previous?.restored ? null : previous)
    }
    apply(action)
  }, [])
  const selectNode = useCallback((id: string, toggle: boolean) => {
    dispatch({ type: toggle ? 'toggle' : 'select', id })
  }, [])
  const [health, setHealth] = useState(false)
  const [timeline, setTimeline] = useState(false)
  const [library, setLibrary] = useState(false)
  const [mode, setMode] = useState<GraphMode>('experiments')
  const [focus, setFocus] = useState<string>()
  const [libraryId, setLibraryId] = useState<string>()
  const scan = useLiterature(!!state.graph && (library || mode !== 'experiments'))
  const openPaper = useCallback((item: Paper) => {
    setLibraryId(item.id)
    setLibrary(true)
  }, [])
  const [paper, setPaper] = useState<Paper | null>(null)
  const [showRuns, setShowRuns] = useState(false)
  const monitoring = !!state.graph?.monitor_runs
  const monitor = useRunMonitor(monitoring && showRuns, api.dashboard)
  const partial = !!(monitor.data?.pending_count || monitor.data?.overflow_count
    || monitor.data?.unverified_count || monitor.data?.runs.some(run => run.stale))
  const indicators = useMemo(() => monitoring && monitor.data
    ? runIndicators(monitor.data.runs, monitor.checked, !!monitor.error) : undefined,
  [monitoring, monitor.data, monitor.checked, monitor.error])
  const [repositories, setRepositories] = useState<string[]>([])
  const canvas = useCanvas(repositories, route.alias, state.graph)
  const [linked, setLinked] = useState<{ head: string; commit: string; manifest: ExperimentManifest }>()
  const [linkError, setLinkError] = useState('')
  const [copyError, setCopyError] = useState('')
  const [copied, setCopied] = useState('')
  const opened = useRef(false)
  const graphLoad = useRef(0)
  const [navigation, setNavigation] = useState<GraphNavigation>()
  const [initialized, setInitialized] = useState(false)
  const [refreshing, setRefreshing] = useState(true)
  const [sideWidth, setSideWidth] = useState(DEFAULT_SIDE_WIDTH)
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
    const version = ++graphLoad.current
    try {
      const graph = await api.graph(signal)
      if (signal?.aborted || version !== graphLoad.current) return
      dispatch({ type: 'graph_loaded', graph })
      if (!opened.current && route.experiment) {
        const id = route.experiment
        try {
          const node = graphIndex(graph).get(id)
          if (!node) throw new Error('Unknown experiment.')
          const target = parseFileTarget(new URL(window.location.href))
          if (target) {
            const file = await loadTarget(target, signal)
            if (signal?.aborted) return
            dispatch({ type: 'select_pinned', id, commit: file.listing.commit })
            setReader({ ...file, repository: route.alias || graph.repository || 'Repository' })
          } else if (route.commit !== null) {
            let commit = route.commit.toLowerCase()
            if (commit.length === node.commit.length && /^[a-f0-9]+$/.test(commit)) {
              // Full pins use the server's revision and manifest validation. Only
              // abbreviated IDs need a history scan to disambiguate them.
              const file = await api.file(id, 'experiment.json', commit, signal)
              if (signal?.aborted) return
              const manifest: ExperimentManifest = JSON.parse(file.content)
              if (file.commit !== commit || file.path !== 'experiment.json' || manifest.id !== id) {
                throw new Error('Unexpected experiment revision.')
              }
              setLinked({ head: node.commit, commit, manifest })
            } else {
              commit = resolvePin(commit, await api.commits(id, signal))
            }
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
      if (version === graphLoad.current && !isAbortError(error)) dispatch({ type: 'graph_failed', error: toApiError(error) })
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
      if (!controller.signal.aborted) {
        setRefreshing(false)
        setInitialized(true)
      }
    })
    return () => controller.abort()
  }, [loadGraph])

  const onRefresh = useCallback(() => {
    setRefreshing(true)
    const controller = new AbortController()
    void loadGraph(controller.signal).finally(() => setRefreshing(false))
    return () => controller.abort()
  }, [loadGraph])

  const selected = state.graph && state.selectedId !== null ? graphIndex(state.graph).get(state.selectedId) : undefined
  const pin = state.revision.kind === 'pinned' ? state.revision.commit : selected?.commit
  const lostPin = session && state.graph && [...state.selection.keys()].some(id => !graphIndex(state.graph!).has(id))
  const excerpt = evidence?.excerpt
  const current = excerpt && (excerpt.id !== state.selectedId || excerpt.commit !== pin) ? null : evidence
  const comparison = useComparison()
  const pins = useMemo(() => comparison.pins.map(item => item.excerpt), [comparison.pins])
  const { live, setLive, offline, syncError, excerptError, canPin } = useLive(
    state, onRefresh, refreshing || reader !== null, current?.excerpt, pins, navigation?.request,
    session?.id, connecting || Boolean(lostPin || (session && anchor)))
  const reportEvidence = useCallback((value: Evidence | null) => {
    if (value?.excerpt) {
      generation.current++
      setAnchor(null)
    }
    // Reader cleanup can report a collapsed range after a different session
    // has restored its evidence. That excerpt belongs to the session itself.
    setEvidence(previous => value === null && previous?.restored ? previous : value)
  }, [])
  const research = useMemo<Research>(() => anchor ?? {
    experiments: snapshot(state), focus: state.selectedId, excerpt: current?.excerpt, pinned_excerpts: pins,
  }, [anchor, state, current, pins])
  function restore(target: Research) {
    apply({ type: 'restore', experiments: target.experiments, focus: target.focus ?? null })
    setAnchor(null)
    setReader(null)
    const describe = (excerpt: NonNullable<Research['excerpt']>) => ({ excerpt, label: excerpt.id + ' · ' + excerpt.path })
    setEvidence(target.excerpt ? { ...describe(target.excerpt), restored: true } : null)
    comparison.setPins((target.pinned_excerpts ?? []).map(describe))
    setSearch('')
    setFilters(defaults)
    setNavigation({ ids: target.experiments.map(item => item.id), fit: true, request: crypto.randomUUID() })
  }
  function returnToSelection() {
    if (!anchor) return
    generation.current++
    restore(anchor)
    if (session) void sessionApi.reset(session.id).catch(() => setSessionError('Could not reset the agent view.'))
  }
  const returnButton = anchor && <button onClick={returnToSelection} title="Restore the experiments and commits you selected">
    Return to selection
  </button>
  function read(file: ReadTarget) {
    dispatch({ type: 'select_pinned', id: file.experimentId, commit: file.listing.commit })
    // Reopen even the same file after tab or Markdown mode changes.
    setReader(previous => ({
      ...file,
      requestId: (previous?.requestId ?? 0) + 1,
      repository: route.alias || state.graph?.repository || 'Repository',
    }))
  }
  const contextBar = <>
    {reader && returnButton}
    <EvidenceBar evidence={current} clear={() => setEvidence(null)}
      error={syncError ? 'Agent context out of sync. Retrying…' : excerptError}>
      {current?.excerpt && <PinButton comparison={comparison}
        item={{ ...current, excerpt: current.excerpt }} enabled={canPin} />}
    </EvidenceBar>
    <ComparisonList comparison={comparison} onRead={read} syncError={syncError} />
  </>
  const included = useMemo(() => new Set(state.selection.keys()), [state.selection])
  const [filters, setFilters] = useState(saved.filters)
  const latestState = useRef({ state, pins })
  useLayoutEffect(() => { latestState.current = { state, pins } }, [state, pins])
  const navigate = async (command: Navigation, signal: AbortSignal) => {
    const start = generation.current
    if (command.action === 'switch') return
    const targeted = 'id' in command || 'ids' in command
    // Verify tips even with live updates off or the terminal in focus.
    // A failed check must never turn a cached graph into a verified one.
    let reload = false
    if (targeted) {
      const heads = state.stale ? null : await api.heads(signal).catch(() => null)
      if (signal.aborted) return
      reload = !heads || changed(state.graph!, heads)
    }
    const graph = reload ? await api.graph(signal) : state.graph!
    if (signal.aborted) return
    const available = graphIndex(graph)
    let ids = 'id' in command ? [command.id] : 'ids' in command ? command.ids : []
    if (ids.some(id => !available.has(id))) throw new Error('Experiment disappeared')
    if (command.action === 'highlight' && command.direction) {
      const options = traversalOptions(graph, ids[0], included).local!
      ids = [...options[command.direction]]
    }
    if (command.action === 'fit' && !ids.length) ids = [...included].filter(id => available.has(id))
    // Verify the reader can load before replacing the user's view or acknowledging
    // an agent open. Fetch the module alongside the pinned directory listing.
    const [file, view] = command.action === 'open' ? await Promise.all([
      loadTarget({
        experiment_id: command.id, path: command.path, commit: command.commit, line: command.line,
      }, signal),
      loadReader(),
    ]) : [null]
    if (signal.aborted) return
    if (start !== generation.current) throw new Error('User changed selection')
    // Apply the complete target before acknowledging. A failed load leaves the old view intact.
    const actions: Parameters<typeof reducer>[1][] = []
    if (reload) {
      graphLoad.current++
      actions.push({ type: 'graph_loaded', graph })
    }
    if ('id' in command) {
      actions.push({ type: 'clear' }, { type: 'select_pinned', id: command.id, commit: command.commit })
    } else if (command.action === 'highlight') {
      actions.push({ type: 'traverse', ids: new Set(ids), focus: ids[0] })
    } else if (command.action === 'clear') actions.push({ type: 'clear' })
    flushSync(() => {
      setEvidence(null)
      setLibrary(false)
      setHealth(false)
      setTimeline(false)
      setShowRuns(false)
      setMode('experiments')
      setFocus(undefined)
      setLinkError('')
      if (command.action !== 'graph') {
        setPaper(null)
        setSearch('')
        setFilters(defaults)
      }
      setAnchor(research)
      actions.forEach(apply)
      setReader(previous => file ? {
        ...file, view, requestId: (previous?.requestId ?? 0) + 1,
        repository: route.alias || graph.repository || 'Repository',
      } : null)
      setNavigation({ request: command.request_id, ids, fit: command.action === 'fit' ||
        command.action === 'show' || command.action === 'open' ||
        (command.action === 'highlight' && command.fit) })
    })
    // The user may have focus in a terminal. Publish explicit selection changes there too.
    if (!session && (current?.excerpt || 'id' in command || command.action === 'highlight' || command.action === 'clear')) {
      const latest = latestState.current
      await publishSelection(snapshot(latest.state), undefined, latest.pins)
    }
  }
  const agent = useAgent(initialized && !!state.graph && !connecting, navigate, session?.id)

  function detach() {
    generation.current++
    agent.follow(false)
    setSession(undefined)
    setSessionError('')
    if (independent.current) restore(independent.current)
    independent.current = null
  }
  async function connect(item?: Session) {
    if (!item) return detach()
    if ((item.alias ?? '') !== route.alias) {
      try { transfer(item.id, item.alias ?? '') }
      catch { setSessionError('Open the repository first, then choose the session.') }
      return
    }
    agent.follow(false)
    setConnecting(true)
    setSessionError('')
    const start = ++generation.current
    try {
      const saved = await sessionApi.read(item.id)
      if (generation.current !== start) return
      const target = saved.research
      if (target.experiments.some(e => !graphIndex(state.graph!).has(e.id))) {
        throw new Error('Refresh the graph before opening this session.')
      }
      independent.current ??= research
      flushSync(() => {
        restore(target)
        setSession(saved)
      })
      if (saved.view.initiated_by === 'agent') {
        await latestNavigate.current({ ...saved.view, request_id: crypto.randomUUID() }, new AbortController().signal)
      }
    } catch {
      setSessionError('Could not restore this session or view. Refresh the graph or choose another session.')
    } finally { setConnecting(false) }
  }
  const latestNavigate = useRef(navigate)
  const transferStarted = useRef(false)
  useLayoutEffect(() => {
    latestNavigate.current = navigate
    if (!initialized || !state.graph) return
    if (pending && !transferStarted.current) {
      transferStarted.current = true
      clearTransfer()
      void connect({ id: pending, alias: route.alias, repository: route.alias, name: '', following: false })
    }
    // Native Open in Agent requests a fresh session. No native command handler is exposed to the page.
    window.startResearchSession = async (name, alias) => {
      if (alias !== route.alias || connecting || state.stale || linkError) throw new Error('Wait for a valid graph')
      const start = ++generation.current
      const created = await sessionApi.create(name, research)
      if (generation.current !== start) throw new Error('Selection changed')
      independent.current ??= research
      agent.follow(false)
      setSessionError('')
      if (anchor) restore(research)
      else apply({ type: 'restore', experiments: research.experiments, focus: research.focus })
      setSession(created)
      return created.id
    }
    return () => { delete window.startResearchSession }
  })
  const link = selected && pin ? experimentLink(selected.manifest.id, pin) : ''
  useEffect(() => {
    if (!state.graph || !route.alias || session || anchor || connecting) return
    try {
      sessionStorage.setItem(sessionKey, JSON.stringify({
        selection: [...state.selection], selectedId: state.selectedId, search, filters,
      }))
    } catch { /* Storage is optional. */ }
  }, [state.graph, state.selection, state.selectedId, filters, search, session, anchor, connecting])

  useEffect(() => {
    if (opened.current && !linkError && route.experiment && !reader) {
      history.replaceState(null, '', link || root || '/')
    }
  }, [link, linkError, reader])

  const results = useExplorerSearch(state.graph, filters, search)
  const { active, matches: searchMatches } = results
  // A literature highlight is a view of specific tips, never an agent selection.
  const citations = useMemo(() => {
    if (!paper || !state.graph) return null
    const heads = graphIndex(state.graph)
    return new Set(paper.references.filter(ref => heads.get(ref.experiment_id)?.commit === ref.commit)
      .map(ref => ref.experiment_id))
  }, [state.graph, paper])

  return (
    <ActiveExcerpt.Provider value={current?.excerpt}><div className="app">
      <header className="app__header">
        <div className="explorer-heading">
          <h1>Research Explorer</h1>
          {repositories.length > 1 ? <RepositoryPicker canvas={canvas} /> :
            (route.alias || state.graph?.repository) && <span className="repository-name">
              {route.alias || state.graph?.repository}
            </span>}
        </div>
        <div className="app__header-actions">
          <ExplorerSearch key={navigation?.request} reading={reader !== null}
            query={search} change={value => { setPaper(null); setSearch(value) }} results={results}
            onGraph={() => setReader(null)}
            onExperiment={id => { setReader(null); dispatch({ type: 'select', id }) }}
            onRead={read} />
          <label title="Check local branches in the active repository for changes">
            <input type="checkbox" checked={live} onChange={e => setLive(e.target.checked)} />
            Live updates
          </label>
          {state.graph && <SessionPicker active={session} busy={connecting} change={connect} />}
          {returnButton}
          {state.graph && <label title="Let a local coding agent navigate this tab. No desktop access.">
            <input type="checkbox" checked={agent.enabled} disabled={!initialized || connecting}
              onChange={event => agent.follow(event.target.checked)} />
            Follow agent{agent.enabled && !agent.connected ? ' (connecting…)' : ''}
          </label>}
          {state.graph && <button onClick={() => setTimeline(true)} aria-haspopup="dialog">Timeline</button>}
          {state.graph && <button onClick={() => setHealth(true)} aria-haspopup="dialog">Health</button>}
          {state.graph && <button onClick={() => {
            setLibraryId(focus ?? paper?.id)
            setLibrary(true)
          }} aria-haspopup="dialog">Literature</button>}
          {monitoring && <button onClick={() => setShowRuns(true)} aria-haspopup="dialog"
            title="Check rex runs across this repository">Runs</button>}
          {monitoring && monitor.checked > 0 && <span className="muted" title="Last dashboard snapshot across all commits">
            {monitor.error ? 'Stale' : partial ? 'Partial snapshot' : 'Snapshot'} · {new Date(monitor.checked).toLocaleTimeString()}
          </span>}
          {state.stale && <span className="badge badge--stale">stale (refresh failed)</span>}
          <button onClick={toggleTheme}>{theme === 'dark' ? 'Light mode' : 'Dark mode'}</button>
          <button onClick={onRefresh} disabled={refreshing}>
            {refreshing ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>
      {lostPin && <div role="alert" className="error">A selected experiment is missing. Restore it or clear the selection to resume sharing.</div>}
      {sessionError && <div role="alert" className="error">{sessionError}</div>}
      {agent.message && <div role="status" className="error">{agent.message}</div>}
      {live && offline && <div role="status">Live updates unavailable. Retrying…</div>}
      {syncError && <div role="status">Agent selection out of sync. Retrying…</div>}
      {linkError && <div role="alert" className="error">
        Cannot open experiment link. {linkError} <a href={root || '/'}>Open repository</a>
      </div>}
      {state.graph && state.graph.nodes.length > 0 && (
        <Progress graph={state.graph} filters={filters} change={value => { setPaper(null); setFilters(value) }}
          active={active} count={searchMatches.size}
          reset={() => { setPaper(null); setFilters(defaults); setSearch('') }} />
      )}
      {paper && citations && <div className="lit-highlight" role="status">
        <strong>Literature · {paper.title}</strong>
        <span>{citations.size} experiments highlighted</span>
        {paper.references.some(ref => !citations.has(ref.experiment_id)) &&
          <span>Some revisions changed. Reopen Literature to update.</span>}
        <button onClick={() => setPaper(null)}>Clear highlight</button>
      </div>}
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

      {state.graph && state.graph.nodes.length === 0 && canvas.visible.length < 2 && !state.error && (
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

      {state.graph && (state.graph.nodes.length > 0 || canvas.visible.length > 1) && (
        <main className="app__main">
          <GraphPane
            canvas={canvas}
            navigation={navigation}
            papers={{
              mode, scan, focus, open: openPaper,
              clearFocus: () => setFocus(undefined),
              change: next => {
                setMode(next)
                setPaper(null)
                if (next === 'experiments') setFocus(undefined)
              },
            }}
            runIndicators={indicators}
            key={state.graph.github_url ?? state.graph.repository}
            graph={state.graph}
            selectedId={state.selectedId}
            theme={theme}
            searchMatches={citations ?? searchMatches}
            hasSearch={citations !== null || active}
            included={included}
            onTraverse={(ids, focus) => dispatch({ type: 'traverse', ids, focus })}
            onSelect={selectNode}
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
                  pauseRuns={showRuns}
                  key={`inspector:${selected.manifest.id}:${selected.commit}`}
                  graph={state.graph}
                  node={selected}
                  linkedManifest={linked && linked.head === selected.commit && linked.commit === pin &&
                    linked.manifest.id === selected.manifest.id ? linked.manifest : undefined}
                  revision={state.revision}
                  onSelectExperiment={(id) => dispatch({ type: 'select', id })}
                  onSelectParent={(id, commit) => dispatch({ type: 'select_pinned', id, commit })}
                  onReturnToHead={() => dispatch({ type: 'return_to_head' })}
                  onClose={() => dispatch({ type: 'deselect' })}
                />
                <FilePanel
                  onEvidence={reader ? undefined : reportEvidence}
                  key={`files:${selected.manifest.id}:${pin}`}
                  experimentId={selected.manifest.id}
                  revision={{ kind: 'pinned', commit: pin! }}
                  onRead={(listing, path) => setReader({
                    experimentId: selected.manifest.id, listing, path,
                    repository: route.alias || state.graph?.repository || 'Repository',
                  })}
                />
              </div>
            </>
          )}
        </main>
      )}
      {timeline && state.graph && <Timeline
        repository={route.alias || state.graph.repository || 'Repository'}
        graph={state.graph} selection={included}
        onInspect={(id, commit) => {
          dispatch({ type: 'select_pinned', id, commit })
          setTimeline(false)
        }}
        onClose={() => setTimeline(false)} />}
      {health && state.graph && <HealthDashboard
        repository={route.alias || state.graph.repository || 'Repository'}
        graph={state.graph}
        onInspect={(id, commit) => {
          setReader(null)
          dispatch({ type: 'select_pinned', id, commit })
          setHealth(false)
        }}
        onClose={() => setHealth(false)} />}
      {library && state.graph && <Literature
        graph={state.graph}
        repository={route.alias || state.graph.repository || 'Repository'}
        initial={libraryId}
        scan={scan}
        onConnections={item => {
          setPaper(null)
          setFocus(item.id)
          setMode('literature')
          setLibrary(false)
        }}
        onInspect={(id, commit) => {
          dispatch({ type: 'select_pinned', id, commit })
          setLibrary(false)
        }}
        onHighlight={item => {
          setMode('experiments')
          setFocus(undefined)
          setPaper(item)
          setLibrary(false)
        }}
        onClose={() => setLibrary(false)} />}
      {showRuns && state.graph?.monitor_runs && <RunDashboard
        repository={route.alias || state.graph.repository || 'Repository'}
        monitor={monitor}
        onClose={() => setShowRuns(false)}
        onInspect={(id, commit) => {
          dispatch({ type: 'select_pinned', id, commit })
          setShowRuns(false)
        }} />}
      {!reader && contextBar}
      {reader && <Reader key={reader.requestId}
        onEvidence={reportEvidence} contextBar={contextBar}
        stopFollowing={agent.enabled ? () => agent.follow(false) : undefined}
        session={reader} onClose={() => setReader(null)} />}
    </div></ActiveExcerpt.Provider>
  )
}
