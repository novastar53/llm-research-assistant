import type { ApiError, Graph } from './types'

/** Which revision of the selected experiment is being viewed. */
export type Revision = { kind: 'head' } | { kind: 'pinned'; commit: string }

/** A file that the copilot asked the explorer to open at an exact commit. */
export interface FileRequest {
  path: string
  commit: string
  nonce: number
}

export interface ExplorerState {
  graph: Graph | null
  /** Error from the most recent graph load. */
  error: ApiError | null
  /** True when `graph` is retained from before a failed refresh. */
  stale: boolean
  selection: ReadonlyMap<string, Revision>
  selectedId: string | null
  revision: Revision
  requestedFile: FileRequest | null
}

export const initialState: ExplorerState = {
  graph: null,
  error: null,
  stale: false,
  selection: new Map(),
  selectedId: null,
  revision: { kind: 'head' },
  requestedFile: null,
}

export type Action =
  | { type: 'graph_loaded'; graph: Graph }
  | { type: 'graph_failed'; error: ApiError }
  | { type: 'select'; id: string }
  | { type: 'select_pinned'; id: string; commit: string }
  | { type: 'open_source'; id: string; commit: string; path: string }
  | { type: 'return_to_head' }
  | { type: 'toggle'; id: string }
  | { type: 'traverse'; ids: ReadonlySet<string>; focus: string | null }
  | { type: 'clear' }
  | { type: 'deselect' }

/**
 * Selection/revision state machine (spec section 6, "Required behavior").
 *
 * - Selecting always clears the file selection implicitly (components key
 *   their file state on selectedId+revision) and restores the selected experiment’s pin.
 * - A new graph follows HEAD automatically for HEAD viewers (the UI always
 *   renders the selected node from the current graph object), while pinned
 *   revisions are kept as-is.
 * - A failed refresh keeps the old graph and marks it stale, so old content
 *   is never shown as if it were fresh.
 */
export function reducer(state: ExplorerState, action: Action): ExplorerState {
  if (action.type === 'traverse') {
    const selection = new Map<string, Revision>()
    for (const id of action.ids) selection.set(id, state.selection.get(id) ?? { kind: 'head' })
    const selectedId = action.focus && selection.has(action.focus) ? action.focus : null
    return {
      ...state, selection, selectedId,
      revision: selectedId ? selection.get(selectedId)! : { kind: 'head' },
      requestedFile: selectedId && selectedId === state.selectedId ? state.requestedFile : null,
    }
  }
  if (action.type === 'clear') {
    return { ...state, selectedId: null, selection: new Map(), revision: { kind: 'head' }, requestedFile: null }
  }
  if (action.type === 'toggle') {
    const selection = new Map(state.selection)
    if (selection.delete(action.id)) {
      if (action.id !== state.selectedId) return { ...state, selection }
      const last = [...selection.keys()].at(-1) ?? null
      return { ...state, selection, selectedId: last, requestedFile: null,
        revision: last ? selection.get(last)! : { kind: 'head' } }
    }
    selection.set(action.id, { kind: 'head' })
    return reducer({ ...state, selection }, { type: 'select', id: action.id })
  }
  const next = inspect(state, action)
  const selection = new Map(action.type === 'select' && !state.selection.has(action.id)
    ? [] : state.selection)
  if (action.type === 'graph_loaded') {
    const ids = new Set(action.graph.nodes.map((node) => node.manifest.id))
    for (const id of selection.keys()) if (!ids.has(id)) selection.delete(id)
  }
  if (next.selectedId) selection.set(next.selectedId, next.revision)
  return { ...next, selection }
}

function inspect(state: ExplorerState, action: Exclude<Action, { type: 'toggle' | 'clear' | 'traverse' }>): ExplorerState {
  switch (action.type) {
    case 'select':
      return { ...state, selectedId: action.id, revision: state.selection.get(action.id) ?? { kind: 'head' }, requestedFile: null }
    case 'select_pinned':
      return {
        ...state,
        selectedId: action.id,
        revision: { kind: 'pinned', commit: action.commit },
        requestedFile: null,
      }
    case 'open_source':
      return {
        ...state,
        selectedId: action.id,
        revision: { kind: 'pinned', commit: action.commit },
        requestedFile: {
          path: action.path,
          commit: action.commit,
          nonce: (state.requestedFile?.nonce ?? 0) + 1,
        },
      }
    case 'return_to_head':
      return { ...state, revision: { kind: 'head' }, requestedFile: null }
    case 'deselect':
      return { ...state, selectedId: null, revision: { kind: 'head' }, requestedFile: null }
    case 'graph_loaded': {
      const stillThere = action.graph.nodes.some(
        (node) => node.manifest.id === state.selectedId,
      )
      return {
        ...state,
        graph: action.graph,
        error: null,
        stale: false,
        selectedId: stillThere ? state.selectedId : null,
        revision: stillThere ? state.revision : { kind: 'head' },
        requestedFile: stillThere ? state.requestedFile : null,
      }
    }
    case 'graph_failed':
      return { ...state, error: action.error, stale: state.graph !== null }
  }
}
