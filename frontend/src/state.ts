import { graphIndex } from './graphIndex'
import type { ApiError, Graph } from './types'

/** Which revision of the selected experiment is being viewed. */
export type Revision = { kind: 'head' } | { kind: 'pinned'; commit: string }

export interface ExplorerState {
  graph: Graph | null
  /** Error from the most recent graph load. */
  error: ApiError | null
  /** True when `graph` is retained from before a failed refresh. */
  stale: boolean
  selection: ReadonlyMap<string, Revision>
  selectedId: string | null
  revision: Revision
}

export const initialState: ExplorerState = {
  graph: null,
  error: null,
  stale: false,
  selection: new Map(),
  selectedId: null,
  revision: { kind: 'head' },
}

export type Action =
  | { type: 'restore'; experiments: { id: string; commit: string }[]; focus: string | null }
  | { type: 'resume'; selection: ReadonlyMap<string, Revision>; focus: string | null }
  | { type: 'graph_loaded'; graph: Graph }
  | { type: 'graph_failed'; error: ApiError }
  | { type: 'select'; id: string }
  | { type: 'select_pinned'; id: string; commit: string }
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
  if (action.type === 'restore' || action.type === 'resume') {
    const selection = new Map<string, Revision>()
    if (action.type === 'restore') {
      for (const { id, commit } of action.experiments) selection.set(id, { kind: 'pinned', commit })
    } else if (state.graph) {
      // A live refresh can remove a branch while Open in Agent is pending.
      // Reconcile the independent view against the graph at dispatch time.
      const nodes = graphIndex(state.graph)
      for (const [id, revision] of action.selection) if (nodes.has(id)) selection.set(id, revision)
    }
    const selectedId = action.focus && selection.has(action.focus) ? action.focus : null
    return { ...state, selection, selectedId,
      revision: selectedId ? selection.get(selectedId)! : { kind: 'head' } }
  }
  if (action.type === 'traverse') {
    const selection = new Map<string, Revision>()
    for (const id of action.ids) selection.set(id, state.selection.get(id) ?? { kind: 'head' })
    const selectedId = action.focus && selection.has(action.focus) ? action.focus : null
    return {
      ...state, selection, selectedId,
      revision: selectedId ? selection.get(selectedId)! : { kind: 'head' },
    }
  }
  if (action.type === 'clear') {
    return { ...state, selectedId: null, selection: new Map(), revision: { kind: 'head' } }
  }
  if (action.type === 'toggle') {
    const selection = new Map(state.selection)
    if (selection.delete(action.id)) {
      if (action.id !== state.selectedId) return { ...state, selection }
      const last = [...selection.keys()].at(-1) ?? null
      return { ...state, selection, selectedId: last,
        revision: last ? selection.get(last)! : { kind: 'head' } }
    }
    selection.set(action.id, { kind: 'head' })
    return reducer({ ...state, selection }, { type: 'select', id: action.id })
  }
  const next = inspect(state, action)
  const selection = new Map(action.type === 'select' && !state.selection.has(action.id)
    ? [] : state.selection)
  if (action.type === 'graph_loaded') {
    const ids = graphIndex(action.graph)
    for (const id of selection.keys()) if (!ids.has(id)) selection.delete(id)
  }
  if (next.selectedId) selection.set(next.selectedId, next.revision)
  return { ...next, selection }
}

function inspect(state: ExplorerState, action: Exclude<Action, { type: 'toggle' | 'clear' | 'traverse' | 'restore' | 'resume' }>): ExplorerState {
  switch (action.type) {
    case 'select':
      return { ...state, selectedId: action.id, revision: state.selection.get(action.id) ?? { kind: 'head' } }
    case 'select_pinned':
      return {
        ...state,
        selectedId: action.id,
        revision: { kind: 'pinned', commit: action.commit },
      }
    case 'return_to_head':
      return { ...state, revision: { kind: 'head' } }
    case 'deselect':
      return { ...state, selectedId: null, revision: { kind: 'head' } }
    case 'graph_loaded': {
      const stillThere = state.selectedId !== null && graphIndex(action.graph).has(state.selectedId)
      return {
        ...state,
        graph: action.graph,
        error: null,
        stale: false,
        selectedId: stillThere ? state.selectedId : null,
        revision: stillThere ? state.revision : { kind: 'head' },
      }
    }
    case 'graph_failed':
      return { ...state, error: action.error, stale: state.graph !== null }
  }
}
