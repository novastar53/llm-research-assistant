import { getJson, postJson } from './api'
import type { Excerpt } from './evidence'
import { route } from './workspace'

export interface Research {
  experiments: { id: string; commit: string }[]
  focus: string | null
  excerpt?: Excerpt
  pinned_excerpts?: Excerpt[]
}

export interface Session {
  id: string
  alias: string | null
  name: string
  repository: string
  revision: number
  updated_at?: string
  experiment_count?: number
  pin_count?: number
  ownership?: { state: 'attached' | 'detached' | 'unknown'; agent?: 'codex' | 'claude' | null }
}

export interface SavedSession extends Session {
  research: Research
}

export type SessionWorkspace = {
  kind: 'repository' | 'managed' | 'existing' | 'snapshot'
  branch: string | null
  commit: string
  path: string
  dirty: boolean
  token: string
} | { kind: 'unknown'; warning: string; dirty: null }

declare global {
  interface Window {
    showResearchSessions?: (detached: boolean) => boolean
    explorerNativeAttach?: boolean
    explorerNativeWorkspace?: boolean
    startResearchSession?: (name: string, alias: string) => Promise<string>
  }
}

export type CleanupPlan = {
  session: string | null
  kind?: 'unclaimed'
  activity?: 'in_use' | 'no_activity_detected' | 'unknown'
  warning?: string
  path: string
  branch: string | null
  commit: string | null
  token?: string
  blocked?: string
}

export type BranchWorkspace = {
  experiment: string
  title: string
  branch: string
  commit: string
  paths: string[]
  state: 'available' | 'occupied' | 'reserved' | 'not_created' | 'blocked'
  session?: Session
  reason?: string
  activity?: 'no_activity_detected' | 'unknown' | 'in_use'
  dirty?: boolean
}

const cleanupUrl = '/api/explorer/workspaces/cleanup'

export const sessionApi = {
  branches: (alias: string, signal: AbortSignal) =>
    getJson<BranchWorkspace[]>('/api/explorer/workspaces/branches', signal, undefined, alias),
  list: () => getJson<Session[]>('/api/explorer/sessions'),
  workspaces: (alias: string, signal: AbortSignal) =>
    getJson<Record<string, SessionWorkspace>>('/api/explorer/workspaces', signal, undefined, alias),
  rename: (item: Session, name: string) =>
    postJson<Session>('/api/explorer/sessions/rename?session=' + item.id,
      { name, expected_update: item.updated_at }, undefined, item.alias ?? ''),
  unused: (signal: AbortSignal, includeUnclaimed = false) =>
    getJson<CleanupPlan[]>(cleanupUrl + (includeUnclaimed ? '?include_unclaimed=true' : ''), signal),
  previewClose: (item: Session, signal: AbortSignal) =>
    getJson<CleanupPlan>(cleanupUrl + '?session=' + item.id, signal, undefined, item.alias ?? ''),
  remove: (session: string, token: string) =>
    postJson<{ removed: boolean }>(cleanupUrl, { session, token }),
  removeUnclaimed: (path: string, token: string) =>
    postJson<{ removed: boolean }>(cleanupUrl, { path, token, confirm_unused: true }),
  close: (item: Session, cleanupToken?: string) =>
    postJson<{ closed: true }>('/api/explorer/sessions/close?session=' + item.id,
      { expected_update: item.updated_at, cleanup_token: cleanupToken }, undefined, item.alias ?? ''),
  create: (name: string, research: Research) =>
    postJson<Session>('/api/explorer/sessions', { name, research }),
  read: (id: string) => getJson<SavedSession>('/api/explorer/research?session=' + id),
  update: (id: string, revision: number, research: Research) =>
    postJson<{ revision: number }>('/api/explorer/research?session=' + id + '&revision=' + revision, research),
}

const transferKey = 'explorer:agent-session-transfer'

// Carry only an ID across an explicit repository switch. A normal reload detaches.
export function transfer(id: string, alias: string) {
  sessionStorage.setItem(transferKey, JSON.stringify({ id, alias }))
  window.location.assign('/repos/' + encodeURIComponent(alias))
}

export function pendingSession(): string | undefined {
  try {
    const item = JSON.parse(sessionStorage.getItem(transferKey) ?? 'null')
    if (route.alias && item?.alias === route.alias && /^[a-f0-9]{32}$/.test(item.id)) return item.id
  } catch { /* optional */ }
}

export function clearTransfer() {
  try { sessionStorage.removeItem(transferKey) } catch { /* optional */ }
}
