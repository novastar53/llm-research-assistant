import type { Excerpt } from './evidence'
import { scoped } from './workspace'
import type {
  ApiError,
  CanvasSnapshot,
  Experiment,
  ExperimentCommit,
  FileListing,
  Graph,
  HealthReport,
  LiteratureReport,
  RepositoryRun,
  RunHistory,
  RunProgress,
  RunCosts,
  SearchResults,
  TextFile,
  TimelinePage,
  TimelineQuery,
} from './types'

export class ApiClientError extends Error {
  constructor(
    public status: number,
    public body: ApiError,
  ) {
    super(body.message)
    this.name = 'ApiClientError'
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

function toApiError(error: unknown): ApiError {
  if (error instanceof ApiClientError) return error.body
  if (error instanceof Error) return { code: 'network_error', message: error.message }
  return { code: 'unknown_error', message: String(error) }
}

export async function getJson<T>(url: string, signal?: AbortSignal, headers?: HeadersInit, alias?: string): Promise<T> {
  const response = await fetch(scoped(url, alias), { signal, headers })
  if (!response.ok) {
    let body: ApiError = { code: 'http_error', message: response.statusText }
    try {
      const parsed = (await response.json()) as { error?: ApiError }
      if (parsed?.error) body = parsed.error
    } catch {
      // keep the fallback body
    }
    throw new ApiClientError(response.status, body)
  }
  return (await response.json()) as T
}

export async function postJson<T>(url: string, payload: unknown, signal?: AbortSignal, alias?: string): Promise<T> {
  const response = await fetch(scoped(url, alias), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  })
  if (!response.ok) {
    let body: ApiError = { code: 'http_error', message: response.statusText }
    try {
      const parsed = (await response.json()) as { error?: ApiError }
      if (parsed?.error) body = parsed.error
    } catch {
      // keep the fallback body
    }
    throw new ApiClientError(response.status, body)
  }
  return (await response.json()) as T
}

function revisionQuery(commit: string | null | undefined): string {
  return commit ? `commit=${encodeURIComponent(commit)}` : ''
}

function withQuery(base: string, params: string[]): string {
  const query = params.filter(Boolean).join('&')
  return query ? `${base}?${query}` : base
}

function monitorUrl(path: string, recheck: string[] = []) {
  const params = new URLSearchParams()
  for (const id of recheck) params.append('recheck', id)
  return params.size ? path + '?' + params.toString() : path
}

export const api = {
  audit: (signal: AbortSignal, inactiveDays = 30, includeRuns = false) =>
    getJson<HealthReport>(withQuery('/api/audit', [
      'inactive_days=' + inactiveDays, includeRuns ? 'include_runs=true' : '',
    ]), signal, includeRuns ? { 'X-Scientist-Monitor': '1' } : undefined),
  timeline: (query: TimelineQuery, signal: AbortSignal) =>
    postJson<TimelinePage>('/api/timeline', query, signal),
  literature: (signal: AbortSignal): Promise<LiteratureReport> => getJson('/api/literature', signal),
  pdfUrl: (id: string, commit: string, path: string) =>
    scoped(withQuery(`/api/experiments/${encodeURIComponent(id)}/file/pdf`, [
      revisionQuery(commit), `path=${encodeURIComponent(path)}`,
    ])),
  searchFiles: (query: string, experiments: string[], signal: AbortSignal): Promise<SearchResults> =>
    postJson('/api/search', { query, experiments }, signal),
  costs: (signal: AbortSignal): Promise<RunCosts> =>
    getJson('/api/runs/costs', signal, { 'X-Scientist-Monitor': '1' }),
  progress: (id: string, signal: AbortSignal): Promise<RunProgress> =>
    getJson('/api/runs/' + encodeURIComponent(id) + '/progress', signal, { 'X-Scientist-Monitor': '1' }),
  dashboard: (signal: AbortSignal, recheck?: string[]): Promise<RunHistory<RepositoryRun>> =>
    getJson(monitorUrl('/api/runs', recheck), signal, { 'X-Scientist-Monitor': '1' }),
  runs: (id: string, signal: AbortSignal, recheck?: string[]): Promise<RunHistory> =>
    getJson(monitorUrl(`/api/experiments/${encodeURIComponent(id)}/runs`, recheck), signal, { 'X-Scientist-Monitor': '1' }),
  heads: (signal: AbortSignal) => getJson<Record<string, string>>('/api/heads', signal),
  share: (experiments: { id: string; commit: string }[], excerpt?: Excerpt, pins?: Excerpt[]) =>
    postJson('/api/selection', { experiments, excerpt, pinned_excerpts: pins }),
  canvas: (aliases: string[], signal: AbortSignal) =>
    postJson<CanvasSnapshot>('/api/canvas', { aliases }, signal),
  repositories: (signal?: AbortSignal): Promise<string[]> => getJson('/api/repositories', signal),
  graph: (signal?: AbortSignal): Promise<Graph> => getJson('/api/graph', signal),
  commits: (id: string, signal?: AbortSignal): Promise<ExperimentCommit[]> =>
    getJson(`/api/experiments/${encodeURIComponent(id)}/commits`, signal),
  experiment: (id: string, signal?: AbortSignal): Promise<Experiment> =>
    getJson(`/api/experiments/${encodeURIComponent(id)}`, signal),
  files: (id: string, commit: string | null, signal?: AbortSignal): Promise<FileListing> =>
    getJson(
      withQuery(`/api/experiments/${encodeURIComponent(id)}/files`, [revisionQuery(commit)]),
      signal,
    ),
  file: (
    id: string,
    path: string,
    commit: string | null,
    signal?: AbortSignal,
    reader = false,
  ): Promise<TextFile> =>
    getJson(
      withQuery(`/api/experiments/${encodeURIComponent(id)}/file`, [
        revisionQuery(commit),
        reader ? 'reader=true' : '',
        `path=${encodeURIComponent(path)}`,
      ]),
      signal,
    ),
  /** Same-origin URL serving a committed raster image inline. */
  rawFileUrl: (id: string, path: string, commit: string | null): string =>
    scoped(withQuery(`/api/experiments/${encodeURIComponent(id)}/file/raw`, [
      revisionQuery(commit),
      `path=${encodeURIComponent(path)}`,
    ])),
}

/** Raster formats the backend serves inline (SVG is never served). */
const IMAGE_PATTERN = /\.(png|jpe?g|gif|webp)$/i

export function isImagePath(path: string): boolean {
  return IMAGE_PATTERN.test(path)
}

export { toApiError }
