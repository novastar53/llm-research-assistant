// Mirrors the backend Pydantic models (spec section 3.1). Repository
// controlled strings are rendered as text everywhere; never as HTML.

export type Relationship =
  | 'extends'
  | 'split_from'
  | 'combines'
  | 'replicates'
  | 'validates'

export interface ParentRef {
  id: string
  commit: string
  relationship: Relationship
}

export type ExperimentStatus =
  | 'proposed' | 'in_progress' | 'completed' | 'inconclusive' | 'failed' | 'abandoned'

export interface ExperimentManifest {
  id: string
  title: string
  description: string
  parents: ParentRef[]
  status?: ExperimentStatus | null
  tags?: string[]
}

export interface Experiment {
  branch: string
  commit: string
  manifest: ExperimentManifest
}

export interface Edge {
  source: string
  target: string
  source_commit: string
  relationship: Relationship
}

export interface ExperimentCommit {
  commit: string
  committed_at: string
  subject: string
}

export interface RunSummary {
  stale?: boolean
  run_id: string | null
  source_commit: string
  host: string | null
  state: string | null
  start_at: string | null
  finish_at: string | null
  exit_status: number | null
}

export interface RepositoryRun extends RunSummary {
  experiment_id: string
}

export interface RunHistory<T extends RunSummary = RunSummary> {
  runs: T[]
  unverified_count: number
  pending_count?: number
  overflow_count?: number
}

export interface Graph {
  monitor_runs?: boolean
  repository?: string
  commit_dates?: Record<string, string>
  github_url?: string | null
  nodes: Experiment[]
  edges: Edge[]
}

export type FileKind = 'file' | 'symlink' | 'submodule'

export interface FileEntry {
  path: string
  size: number
  kind: FileKind
}

export interface FileListing {
  commit: string
  files: FileEntry[]
}

export interface TextFile {
  path: string
  commit: string
  content: string
}

export interface ApiError {
  code: string
  message: string
}

export type ChatDestination = 'local' | 'hosted' | 'disabled'

export interface ChatProfileInfo {
  id: string
  label: string
  model: string
  base_url: string
  destination: ChatDestination
}

export interface ChatStatus {
  enabled: boolean
  model: string | null
  base_url: string | null
  destination: ChatDestination
  allow_hosted: boolean
  max_steps: number
  active_profile?: string | null
  profiles?: ChatProfileInfo[]
  error: string | null
}

export interface ChatTurn {
  role: 'user' | 'assistant'
  content: string
}

export interface ChatSource {
  experiment_id: string
  commit: string
  path: string
  title: string
  status: 'full' | 'partial'
  detail: string
  truncated: boolean
}

export interface DroppedSource {
  experiment_id: string
  commit: string
  path: string
  reason: string
}

export interface ChatToolCallInfo {
  name: string
  ok: boolean
  experiment_id: string | null
  commit: string | null
  path: string | null
}

export interface ChatUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  reported: boolean
}

export interface ChatRequest {
  messages: ChatTurn[]
  experiment_id: string | null
  commit: string | null
  profile?: string | null
}

export interface ChatResponse {
  answer: string
  sources: ChatSource[]
  dropped_sources: DroppedSource[]
  tool_calls: ChatToolCallInfo[]
  steps: number
  incomplete: boolean
  warnings: string[]
  usage: ChatUsage | null
  model?: string | null
}

export interface SearchHit {
  experiment_id: string
  commit: string
  path: string
  line: number
  before: string
  match: string
  after: string
  url: string
}

export interface SearchResults {
  hits: SearchHit[]
  total: number
  experiments: string[]
  incomplete: boolean
}

export interface Citation {
  experiment_id: string
  commit: string
  title: string
  label: string
  line: number | null
  url: string | null
  identifiers: string[]
  links: string[]
  pdfs: string[]
  excerpt: string
  issues: string[]
  roles: string[]
  status: 'explicit' | 'unspecified' | 'review'
}

export interface Paper {
  id: string
  title: string
  references: Citation[]
}

export interface LiteratureReport {
  papers: Paper[]
  problems: { experiment_id: string; commit: string; reason: string }[]
  incomplete: boolean
  counts: {
    experiments: number
    papers: number
    references: number
    explicit: number
    unspecified: number
    review: number
    missing: number
  }
}

export type Activity =
  | 'introduced' | 'results' | 'journal' | 'blog' | 'references'
  | 'metadata' | 'code' | 'merge' | 'other' | 'boundary'

export interface TimelineQuery {
  experiments?: string[]
  start?: string
  end?: string
  activity?: Activity
  cursor?: string
}

export interface TimelineEvent {
  experiment_id: string
  commit: string
  is_tip: boolean
  committed_at: string
  subject: string
  activities: Activity[]
  changes: { path: string; status: string; readable: boolean }[]
  omitted: number
}

export interface TimelinePage {
  events: TimelineEvent[]
  next_cursor: string | null
  incomplete: boolean
}

export interface AuditFinding {
  parent_id?: string | null
  parent_pin?: string | null
  evidence_commit?: string | null
  run_id?: string | null
  last_commit_at?: string | null
  code: string
  severity: 'error' | 'warning' | 'info'
  message: string
  experiment_id: string
  commit: string
  path: string | null
  line: number | null
  target: string | null
  url: string | null
}

export interface HealthReport {
  inactive_days: number
  run_check: { status: 'off' | 'unavailable' | 'changed' | 'replaced' } | {
    status: 'checked' | 'partial'
    checked: number
    unverified: number
    pending: number
    overflow: number
  }
  counts: {
    experiments: number
    scanned: number
    affected: number
    errors: number
    warnings: number
    info: number
  }
  incomplete: boolean
  revisions: Record<string, string>
  findings: AuditFinding[]
}
