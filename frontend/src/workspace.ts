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

export function experimentLink(id: string, commit: string) {
  return root + '/experiments/' + encodeURIComponent(id) + '?commit=' + encodeURIComponent(commit)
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
