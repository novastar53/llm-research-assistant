import { BaseEdge, Handle, Position } from '@xyflow/react'
import type { Edge, EdgeProps, Node, NodeProps } from '@xyflow/react'
import type { GraphMode, matchPapers, paperLayout } from './literatureGraph'
import { PAGE_SIZE } from './literatureGraph'
import type { LiteratureScan } from './useLiterature'
import type { Paper } from './types'

type Layout = ReturnType<typeof paperLayout>
type Link = Layout['links'][number]
export type PaperNode = Node<{
  paper: Paper; lane: number; count: number; open: (paper: Paper) => void
}, 'paper'>

export function PaperCard({ data: { paper, lane, count, open } }: NodeProps<PaperNode>) {
  return <>
    <button className="paper-card nodrag nopan" title={paper.title}
      aria-label={'Open paper ' + paper.title} onClick={() => open(paper)}>
      <span>Paper {lane + 1}</span>
      <strong>{paper.title}</strong>
      <small>{count} visible experiment{count === 1 ? '' : 's'}</small>
    </button>
    <Handle type="source" position={Position.Right} />
  </>
}

type CitationEdge = Edge<Link & { combined: boolean; offset: number }, 'citation'>

export function CitationPath({ id, sourceX, sourceY, targetX, targetY, data }: EdgeProps<CitationEdge>) {
  if (!data) return null
  const { label, status, lane, combined, offset } = data
  const x = combined ? targetX : targetX - 114
  const y = combined ? targetY - (lane + 1) * 24 : targetY + offset
  const bend = sourceX + 38 + lane * 18
  // Drop to the top handle outside the label stack in Combined.
  const end = targetX + 92 + lane * 4
  const path = combined
    ? `M${sourceX},${sourceY} H${bend} V${y} H${end} V${targetY - 8} H${targetX} V${targetY}`
    : `M${sourceX},${sourceY} C${sourceX + 70},${sourceY} ${x - 140},${y} ${x - 88},${y} H${x + 84} L${targetX},${targetY}`
  return <g className="citation-path" data-status={status}>
    <title>{label}</title>
    <BaseEdge id={id} path={path} />
    <g transform={`translate(${x},${y})`}>
      <rect x={-86} y={-10} width={172} height={20} rx={5} />
      <text textAnchor="middle" dy="0.35em">
        {lane + 1} · {label.length > 23 ? label.slice(0, 22) + '…' : label}
      </text>
    </g>
  </g>
}

export function citationEdges(links: Link[], combined: boolean): CitationEdge[] {
  const counts = new Map<string, number>()
  for (const { target } of links) counts.set(target, (counts.get(target) ?? 0) + 1)
  const seen = new Map<string, number>()
  return links.map(link => {
    const { source, target, label } = link
    const index = seen.get(target) ?? 0
    seen.set(target, index + 1)
    return {
      id: source + '->' + target, type: 'citation', source, target,
      targetHandle: combined ? 'paper' : undefined,
      selectable: false, ariaLabel: `Paper ${link.lane + 1} · ${target} · ${label}`,
      data: { ...link, combined, offset: (index - (counts.get(target)! - 1) / 2) * 23 },
    }
  })
}

export interface PaperView {
  mode: GraphMode
  change: (mode: GraphMode) => void
  scan: LiteratureScan
  focus?: string
  clearFocus: () => void
  open: (paper: Paper) => void
}

export function PaperControls({ view, layout, matches, setPage }: {
  view: PaperView
  layout: Layout
  matches?: ReturnType<typeof matchPapers>
  setPage: (page: number) => void
}) {
  const { report, error, rescan } = view.scan
  return <div className="graph-actions paper-controls">
    {error ? <span role="alert" className="error">{error}</span>
      : !report ? <span role="status">Reading committed references…</span>
      : <>
        {view.focus && <button onClick={view.clearFocus}>All papers</button>}
        {!layout.total ? <span role="status">No papers for visible experiment tips.</span> : <>
          {layout.total > PAGE_SIZE && <button disabled={!layout.start} aria-label="Previous papers"
            onClick={() => setPage(layout.start / PAGE_SIZE - 1)}>‹</button>}
          <span role="status">Papers {layout.start + 1}–{layout.start + layout.papers.length} of {layout.total}</span>
          {layout.total > PAGE_SIZE && <button disabled={layout.start + PAGE_SIZE >= layout.total}
            aria-label="Next papers" onClick={() => setPage(layout.start / PAGE_SIZE + 1)}>›</button>}
          <span className="paper-key" title="A declared role does not establish a successful outcome">Declared use</span>
          <span className="paper-key unspecified">Unspecified</span>
          <span className="paper-key review">Needs review</span>
        </>}
        {report.incomplete && <span role="status" className="lit-warning">Partial scan</span>}
        {matches?.stale && <span role="status" className="lit-warning">Revisions differ. Refresh and rescan.</span>}
      </>}
    <button disabled={!report && !error} onClick={rescan}>Rescan papers</button>
  </div>
}
