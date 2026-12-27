import { layoutGraph, type PositionedNode } from './layout'
import type { Citation, Graph, LiteratureReport, Paper } from './types'

export type GraphMode = 'experiments' | 'literature' | 'combined'
export const PAGE_SIZE = 6

function relationship(entries: Citation[]) {
  // A graph edge summarizes every occurrence for this experiment and paper.
  // Never promote an uncertain or mixed declaration to an unqualified role.
  const roles = new Set(entries.map(entry => entry.roles.join(' · ')))
  if (entries.some(entry => entry.status === 'review') || roles.size !== 1) {
    return { status: 'review', label: 'Needs review' }
  }
  if (entries.every(entry => entry.status === 'explicit') && entries[0].roles.length) {
    return { status: 'explicit', label: entries[0].roles.join(' · ') }
  }
  return { status: 'unspecified', label: 'Unspecified' }
}

interface Source {
  paper: Paper
  targets: Map<string, Citation[]>
}

export function matchPapers(graph: Graph, report: LiteratureReport) {
  const tips = new Map(graph.nodes.map(node => [node.manifest.id, node.commit]))
  let stale = tips.size !== report.counts.experiments ||
    report.problems.some(p => tips.get(p.experiment_id) !== p.commit)
  const sources: Source[] = []
  for (const paper of report.papers) {
    const targets = new Map<string, Citation[]>()
    for (const entry of paper.references) {
      const id = entry.experiment_id
      if (tips.get(id) !== entry.commit) {
        stale = true
        continue
      }
      const entries = targets.get(id) ?? []
      entries.push(entry)
      targets.set(id, entries)
    }
    if (targets.size) sources.push({ paper, targets })
  }
  // Shared papers first, retaining the scanner's stable order for ties.
  return { sources: sources.sort((a, b) => b.targets.size - a.targets.size), stale }
}

export function paperLayout(
  visible: Graph, sources: Source[], mode: Exclude<GraphMode, 'experiments'>,
  focus: string | undefined, page: number,
) {
  const allowed = new Set(visible.nodes.map(node => node.manifest.id))
  const eligible = sources.filter(source => (!focus || source.paper.id === focus)
    && [...source.targets.keys()].some(id => allowed.has(id)))
  const start = Math.min(page, Math.max(0, Math.ceil(eligible.length / PAGE_SIZE) - 1)) * PAGE_SIZE
  const batch = eligible.slice(start, start + PAGE_SIZE)
  const links = batch.flatMap(({ paper, targets }, lane) =>
    [...targets].filter(([id]) => allowed.has(id)).map(([id, entries]) => ({
      source: 'paper:' + paper.id, target: id, lane, ...relationship(entries),
    })))
  const connected = new Set(links.map(link => link.target))
  let experiments: PositionedNode[]
  if (mode === 'literature') {
    // Order by first citing paper to keep independent groups together.
    experiments = [...connected].map((id, i) => ({ id, depth: 0, x: 0, y: i * 190 }))
  } else {
    experiments = layoutGraph(visible)
    // Preserve lineage columns and row ordering. Leave a track per paper
    // above each occupied row so citation labels never cover experiment cards.
    const rows = [...new Set(experiments.map(p => p.y))].sort((a, b) => a - b)
    const offsets = new Map(rows.map((y, i) => [y, i * (184 + batch.length * 24)]))
    for (const point of experiments) point.y = offsets.get(point.y)!
  }
  const positions = new Map(experiments.map(p => [p.id, p.y]))
  const height = Math.max(...positions.values(), 0)
  // Keep the top row of labels inside the node bounds used by Fit view.
  const headroom = mode === 'combined' ? batch.length * 24 + 20 : 0
  const gap = Math.max(166, (height + headroom) / Math.max(1, batch.length - 1))
  const papers = batch.map(({ paper, targets }, lane) => {
    const ys = [...targets.keys()].flatMap(id => positions.has(id) ? [positions.get(id)!] : [])
    return { paper, lane, count: ys.length, center: ys.reduce((a, b) => a + b, 0) / ys.length }
  }).sort((a, b) => a.center - b.center).map((item, i) => ({
    ...item, id: 'paper:' + item.paper.id,
    position: { x: mode === 'combined' ? -440 : -540,
      y: mode === 'combined' && batch.length === 1 ? -headroom
        : (height - headroom - gap * (batch.length - 1)) / 2 + i * gap + 8 },
  }))
  if (mode === 'combined') {
    // When a track branches to several columns, draw the longest span first
    // so the shorter spans' labels stay in front of the shared line.
    const column = new Map(experiments.map(p => [p.id, p.x]))
    links.sort((a, b) => column.get(b.target)! - column.get(a.target)!)
  }
  return { experiments, papers, links, start, total: eligible.length }
}
