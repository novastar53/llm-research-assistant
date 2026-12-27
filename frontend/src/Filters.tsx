import { useState } from 'react'
import { traversalOptions } from './traversal'
import type { Experiment, ExperimentStatus, Graph } from './types'

export type Status = ExperimentStatus | 'unspecified'
export const statuses: Record<Status, string> = {
  proposed: 'Proposed',
  in_progress: 'In progress',
  completed: 'Completed',
  inconclusive: 'Inconclusive',
  failed: 'Failed',
  abandoned: 'Abandoned',
  unspecified: 'Unspecified',
}
export const defaults = { status: '', tag: '', relationship: '', branch: '', from: '', to: '' }
export type Filters = typeof defaults

function localDay(timestamp?: string) {
  if (!timestamp) return ''
  const d = new Date(timestamp)
  if (Number.isNaN(d.getTime())) return ''
  return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-')
}

export function matchesMetadata({ manifest, branch }: Experiment, query: string) {
  const { id, title, description, status, tags = [], parents } = manifest
  const fields = [id, title, description, branch, statuses[status ?? 'unspecified'],
    ...tags, ...parents.map(p => p.relationship)]
  return fields.join(' ').toLocaleLowerCase().includes(query)
}

export function matchesFor(
  graph: Graph, filters: Filters, query: string, scope?: { status?: string; tag?: string },
) {
  const matches = new Set<string>()
  const branch = filters.branch
    ? traversalOptions(graph, filters.branch, new Set()).local?.descendants ?? new Set<string>()
    : null
  for (const node of graph.nodes) {
    const { manifest, commit } = node
    const { id, parents, tags = [] } = manifest
    const status = manifest.status ?? 'unspecified'
    if (branch && !branch.has(id)) continue
    if (scope?.status && scope.status !== status) continue
    if (scope?.tag && !tags.includes(scope.tag)) continue
    if (filters.status && filters.status !== status) continue
    if (filters.tag && !tags.includes(filters.tag)) continue
    if (filters.relationship && !parents.some(p => p.relationship === filters.relationship)) continue
    if (filters.from || filters.to) {
      const date = localDay(graph.commit_dates?.[commit])
      if (!date || date < filters.from || (filters.to && date > filters.to)) continue
    }
    if (!query || matchesMetadata(node, query)) matches.add(id)
  }
  return matches
}

export function StatusLabel({ status }: { status: Status }) {
  return <span className="status-label"><i aria-hidden="true" data-status={status} />{statuses[status]}</span>
}

interface Props {
  graph: Graph
  filters: Filters
  change: (value: Filters) => void
  reset: () => void
  active: boolean
  count: number
}

export function Progress({ graph, filters, change, reset, active, count }: Props) {
  const [open, setOpen] = useState(false)
  const totals = new Map<Status, number>()
  const tags = new Set<string>()
  const relations = new Set<string>()
  for (const { manifest } of graph.nodes) {
    const key = manifest.status ?? 'unspecified'
    totals.set(key, (totals.get(key) ?? 0) + 1)
    manifest.tags?.forEach(tag => tags.add(tag))
    manifest.parents.forEach(parent => relations.add(parent.relationship))
  }
  function dropdown(key: 'tag' | 'relationship' | 'branch', label: string, options: string[]) {
    const value = filters[key]
    return (
      <label>{label}
        <select value={value} onChange={e => change({ ...filters, [key]: e.target.value })}>
          <option value="">All</option>
          {value && !options.includes(value) && <option value={value}>{value} (missing)</option>}
          {options.sort().map(option => <option key={option}>{option}</option>)}
        </select>
      </label>
    )
  }
  const extra = Object.entries(filters).filter(([key, value]) => key !== 'status' && value).length
  return (
    <section className="progress-strip" aria-label="Experiment progress">
      <strong>{graph.nodes.length} experiments</strong>
      {(Object.keys(statuses) as Status[]).map(status =>
        (totals.has(status) || filters.status === status) && (
          <button key={status} aria-pressed={filters.status === status}
            onClick={() => change({ ...filters, status: status === filters.status ? '' : status })}>
            <StatusLabel status={status} /> {totals.get(status) ?? 0}
          </button>
        ))}
      <button aria-expanded={open} onClick={() => setOpen(!open)}>
        Filters{extra ? ' (' + extra + ')' : ''} {open ? '▴' : '▾'}
      </button>
      {active && <>
        <span role="status">{count} match{count === 1 ? '' : 'es'}</span>
        <button onClick={reset}>Reset filters</button>
      </>}
      {open && <div className="filter-fields">
        {dropdown('tag', 'Tag', [...tags])}
        {dropdown('relationship', 'Relationship', [...relations])}
        {dropdown('branch', 'Branch', graph.nodes.map(n => n.manifest.id))}
        <label>Updated from<input type="date" value={filters.from} max={filters.to}
          onChange={e => change({ ...filters, from: e.target.value })} /></label>
        <label>Through<input type="date" value={filters.to} min={filters.from}
          onChange={e => change({ ...filters, to: e.target.value })} /></label>
      </div>}
    </section>
  )
}
