import { useLayoutEffect, useState } from 'react'

/** Only these coordinates leave the tab. Git supplies the quotation on read. */
export type ResultSelector =
  | { type: 'row'; record: number; header: boolean }
  | { type: 'json'; pointer: string }
  | { type: 'image' }
  | { type: 'plot'; cell: number; output: number; mime: 'image/png' | 'image/jpeg' }

export type Excerpt = {
  id: string
  commit: string
  path: string
} & ({ start: number; end: number } | ResultSelector)

export type PinnedExcerpt = Excerpt & { alias?: string }

export interface Evidence {
  excerpt?: Excerpt
  label: string
  line?: number
}
export type ReportEvidence = (value: Evidence | null) => void
const limit = 16_384

function prefixLength(root: Node, node: Node, offset: number) {
  const prefix = document.createRange()
  prefix.selectNodeContents(root)
  prefix.setEnd(node, offset)
  return prefix.toString().length
}

// markdown-it maps blocks to source lines. Locate each boundary within its own
// block, requiring the earliest and latest possible mappings to agree. This
// avoids jumping to an identical sentence elsewhere or guessing inside math.
function markdownOffset(leaf: Text, offset: number, source: string, lines: number[]) {
  const block = leaf.parentElement?.closest<HTMLElement>('[data-source-lines]')
  if (!block || block.querySelector('.katex')) return
  const [first, last] = block.dataset.sourceLines!.split(':').map(Number)
  const text = source.slice(lines[first], lines[last])
  const normalized = text.replace(/\r\n/g, '\n')
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT)
  const parts: Text[] = []
  while (walker.nextNode()) parts.push(walker.currentNode as Text)
  let start = 0
  for (const node of parts) {
    start = normalized.indexOf(node.data, start)
    if (start < 0) return
    if (node === leaf) break
    start += node.length
  }
  let end = normalized.length
  for (const node of parts.reverse()) {
    if (end < node.length) return
    end = normalized.lastIndexOf(node.data, end - node.length)
    if (end < 0) return
    if (node === leaf) break
  }
  if (start !== end) return
  const position = start + offset
  if (!text.includes('\r')) return lines[first] + position
  // Translate normalized Markdown offsets back to the committed CRLF source.
  let index = 0
  for (let i = 0; i < position; i++, index++) {
    if (text[index] === '\r' && text[index + 1] === '\n') index++
  }
  return lines[first] + index
}

function markdownRange(root: HTMLElement, range: Range, source: string) {
  if (/\r(?!\n)/.test(source)) return
  const lines = [0]
  for (let i = source.indexOf('\n'); i >= 0; i = source.indexOf('\n', i + 1)) lines.push(i + 1)
  // A triple click can end at the start of the next paragraph. Only use
  // text nodes actually intersecting the selection, excluding layout gaps.
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let first: Text | undefined
  let last: Text | undefined
  while (walker.nextNode()) {
    const node = walker.currentNode as Text
    if (!range.intersectsNode(node) || (node === range.startContainer && range.startOffset === node.length)
      || (node === range.endContainer && range.endOffset === 0)) continue
    if (node.parentElement === root && !node.data.trim()) continue
    first ??= node
    last = node
  }
  if (!first || !last) return
  const start = markdownOffset(first, first === range.startContainer ? range.startOffset : 0, source, lines)
  const end = markdownOffset(last, last === range.endContainer ? range.endOffset : last.length, source, lines)
  if (start !== undefined && end !== undefined && end > start) return { start, end }
}

export function capture(root: HTMLElement, range: Range, source: string,
  file: Pick<Excerpt, 'id' | 'commit' | 'path'>, markdown: boolean): Evidence | null {
  if (range.collapsed || !root.contains(range.startContainer) || !root.contains(range.endContainer)) return null
  const selected = range.toString()
  if (!selected.trim()) return null
  const tooLong = { label: 'Selection too long. Select up to 16,384 characters.' }
  if (selected.length > limit) return tooLong
  let span
  if (markdown) {
    span = markdownRange(root, range, source)
    if (!span) return { label: 'Cannot locate this passage. Select it in Source view.' }
  } else {
    const start = prefixLength(root, range.startContainer, range.startOffset)
    span = { start, end: start + selected.length }
    if (source.slice(start, span.end) !== selected) return { label: 'Source changed. Reopen the file.' }
  }
  if (span.end - span.start > limit) return tooLong
  // DOM ranges are UTF-16. Never publish half of a surrogate pair.
  const split = (i: number) => /[\uDC00-\uDFFF]/.test(source.charAt(i))
  if (split(span.start) || split(span.end)) return { label: 'Select complete characters.' }
  let first = 1
  let last = 1
  for (let i = source.indexOf('\n'); i >= 0 && i < span.end - 1; i = source.indexOf('\n', i + 1)) {
    if (i < span.start) first++
    last++
  }
  return {
    excerpt: { ...file, ...span },
    line: first,
    label: first === last ? 'Line ' + first : 'Lines ' + first + '–' + last,
  }
}

export function useEvidenceSource(report: ReportEvidence | undefined, id: string, commit: string,
  path: string, source: string | undefined, markdown: boolean) {
  const [root, setRoot] = useState<HTMLElement | null>(null)
  useLayoutEffect(() => {
    if (!report || !root || !source) return
    let timer: number | undefined
    let hadText = false
    const update = () => {
      window.clearTimeout(timer)
      if (document.hidden || !document.hasFocus()) return
      const selection = document.getSelection()
      const next = selection?.rangeCount === 1
        ? capture(root, selection.getRangeAt(0), source, { id, commit, path }, markdown) : null
      // A collapsed text range must not erase a clicked Markdown figure.
      if (next || hadText) report(next)
      hadText = !!next
    }
    const changed = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(update, 100)
    }
    document.addEventListener('selectionchange', changed)
    document.addEventListener('pointerup', update)
    document.addEventListener('keyup', update)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('selectionchange', changed)
      document.removeEventListener('pointerup', update)
      document.removeEventListener('keyup', update)
      report(null)
    }
  }, [root, report, id, commit, path, source, markdown])
  return setRoot
}

export function EvidenceBar({ evidence, error, clear, children }: {
  evidence: Evidence | null; error: string; clear: () => void; children?: React.ReactNode
}) {
  if (!evidence) return null
  const target = evidence.excerpt
  return <div className="agent-evidence" role="status">
    <strong>Agent context</strong>
    {target && <span title={target.commit}>{target.id} · {target.path}</span>}
    <span>{error || evidence.label}</span>
    {children}
    <button aria-label={target && 'type' in target ? 'Clear result selection' : 'Clear text selection'} onClick={() => {
      document.getSelection()?.removeAllRanges()
      clear()
    }}>×</button>
  </div>
}
