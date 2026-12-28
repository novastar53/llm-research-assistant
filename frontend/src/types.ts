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
  external_references?: ExternalReference[]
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

export interface ExternalReference {
  repository: string
  experiment: string
  commit: string
  relationship: 'extends' | 'reproduces' | 'applies_method' | 'uses_data' | 'contradicts' | 'motivated_by'
}

export interface CanvasLink extends ExternalReference {
  from_alias: string
  from_id: string
  from_commit: string
  target_alias: string | null
  status: 'verified' | 'unmatched' | 'ambiguous' | 'same_repository' | 'unavailable' | 'missing_experiment' | 'invalid_revision'
}

export interface CanvasSnapshot {
  repositories: ({ alias: string; graph: Graph } | { alias: string; error: string })[]
  links: CanvasLink[]
}

export interface RunProgress {
  run_id: string
  source_commit: string
  experiment_id: string
  running: boolean
  samples: Record<string, number>[]
  gpus: { index: number; utilization: number; used_mib: number; total_mib: number }[]
}

interface Charges {
  estimated_usd: string
  billed_usd: string | null
}
interface CostTotal extends Charges {
  rentals: number
  billed_count: number
}
export interface RunCosts {
  totals: CostTotal
  skipped: number
  experiments: (CostTotal & { experiment_id: string })[]
  projects: (CostTotal & { project: string })[]
  runs: (Charges & { run_id: string; experiment_id: string; project: string; synced_at: string | null })[]
}
