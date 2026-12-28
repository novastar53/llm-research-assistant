import { defaults } from './Filters'
import { initialState } from './state'
import type { ExplorerState, Revision } from './state'
import type { ExperimentCommit } from './types'

export function parseRoute(url: URL) {
  let path = url.pathname
  try { path = decodeURIComponent(path) } catch { /* Keep invalid escapes literal. */ }
  const match = /^(?:\/repos\/([A-Za-z0-9_-]+))?(?:\/experiments\/([^/]+))?\/?$/.exec(path)
  const pins = url.searchParams.getAll('commit')
  return {
    alias: match?.[1] ?? '',
    experiment: match?.[2],
    commit: pins.length > 1 ? '' : pins[0] ?? null,
  }
}

export const route = parseRoute(new URL(typeof window === 'undefined' ? 'http://localhost/' : window.location.href))
export const root = route.alias ? '/repos/' + route.alias : ''
export const sessionKey = 'explorer:session:' + route.alias

export function scoped(url: string, alias = route.alias) {
  return alias ? url + (url.includes('?') ? '&' : '?') + 'repo=' + encodeURIComponent(alias) : url
}

export function experimentLink(id: string, commit: string, alias = route.alias) {
  const base = alias ? '/repos/' + encodeURIComponent(alias) : ''
  return base + '/experiments/' + encodeURIComponent(id) + '?commit=' + encodeURIComponent(commit)
}

export function resolvePin(prefix: string, commits: ExperimentCommit[]) {
  const matches = commits.filter(item => item.commit.startsWith(prefix.toLowerCase()))
  if (!/^[a-f0-9]{7,64}$/i.test(prefix) || matches.length !== 1) {
    throw new Error('This commit is missing or ambiguous for this experiment.')
  }
  return matches[0].commit
}

export function restoreSession() {
  const empty = { state: initialState, search: '', filters: defaults }
  if (!route.alias || route.experiment) return empty
  try {
    const saved = JSON.parse(sessionStorage.getItem(sessionKey) ?? 'null')
    if (!saved || typeof saved.search !== 'string' ||
      !Object.keys(defaults).every(key => typeof saved.filters?.[key] === 'string')) return empty
    const selection = new Map<string, Revision>(saved.selection)
    for (const [id, rev] of selection) {
      if (typeof id !== 'string' || !(rev.kind === 'head' ||
        (rev.kind === 'pinned' && /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(rev.commit)))) return empty
    }
    const selectedId = selection.has(saved.selectedId) ? saved.selectedId : null
    const state: ExplorerState = { ...initialState, selection, selectedId,
      revision: selection.get(selectedId) ?? { kind: 'head' } }
    return { state, search: String(saved.search), filters: saved.filters as typeof defaults }
  } catch {
    return empty
  }
}

export function restoreViewport() {
  if (!route.alias || route.experiment) return undefined
  try {
    const view = JSON.parse(sessionStorage.getItem(sessionKey + ':viewport') ?? 'null')
    if (view && [view.x, view.y, view.zoom].every(Number.isFinite) && view.zoom > 0) {
      return { x: Number(view.x), y: Number(view.y), zoom: Number(view.zoom) }
    }
  } catch { /* Storage is optional. */ }
  return undefined
}

export function fileLink(id: string, commit: string, path: string, line?: number, alias = route.alias) {
  return experimentLink(id, commit, alias) + '&file=' + encodeURIComponent(path) +
    (line === undefined ? '' : '&line=' + line)
}

export function parseFileTarget(url: URL) {
  const paths = url.searchParams.getAll('file')
  const lines = url.searchParams.getAll('line')
  if (!paths.length && !lines.length) return null
  const { experiment, commit } = parseRoute(url)
  if (!experiment || !commit || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i.test(commit)) {
    throw new Error('File links require an experiment and full commit ID.')
  }
  if (paths.length !== 1 || !paths[0] || lines.length > 1 ||
    (lines.length && (!/^[1-9]\d*$/.test(lines[0]) || !Number.isSafeInteger(Number(lines[0]))))) {
    throw new Error('Expected one file and an optional positive line number.')
  }
  return { experiment_id: experiment, commit: commit.toLowerCase(), path: paths[0],
    line: lines.length ? Number(lines[0]) : undefined }
}
