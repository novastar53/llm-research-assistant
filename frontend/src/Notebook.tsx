import { useMemo, useState } from 'react'

import { ImageCanvas } from './ImageCanvas'
import { renderMarkdown } from './markdown'
import { useInlineFigures, useResultEvidence } from './resultEvidence'
import { record } from './results'

type Resolve = (path: string) => string | undefined

function text(value: unknown) {
  if (typeof value === 'string') return value
  if (Array.isArray(value) && value.every(piece => typeof piece === 'string')) return value.join('')
  return ''
}

function raster(data: Record<string, unknown>) {
  // Only construct fixed raster URLs from embedded bytes. No repository URL,
  // active MIME bundle or notebook trust flag is used for saved outputs.
  for (const mime of ['image/png', 'image/jpeg']) {
    const bytes = text(data[mime]).replace(/\s/g, '')
    if (!bytes || !/^[A-Za-z0-9+/]+={0,2}$/.test(bytes)) continue
    try {
      const header = atob(bytes.slice(0, 16))
      if (mime === 'image/png' ? header.startsWith('\x89PNG\r\n\x1a\n') : header.startsWith('\xff\xd8\xff')) {
        return 'data:' + mime + ';base64,' + bytes
      }
    } catch { /* Prefer the plain text alternative for malformed data. */ }
  }
}

function SavedPlot({ src, cell, output }: { src: string; cell: number; output: number }) {
  const { choose, selected, clear } = useResultEvidence()
  const alt = 'Saved plot from cell ' + (cell + 1)
  const active = selected?.type === 'plot' && selected.cell === cell && selected.output === output
  const mime = src.startsWith('data:image/png;') ? 'image/png' : 'image/jpeg'
  const select = () => choose({ type: 'plot', cell, output, mime },
    'Cell ' + (cell + 1) + ' · Output ' + (output + 1))
  const [inspect, setInspect] = useState(false)
  const [failed, setFailed] = useState(false)
  if (failed) return <p role="alert">Saved plot could not be decoded.</p>
  return <figure className="saved-plot">
    <button aria-expanded={inspect} onClick={() => setInspect(!inspect)}>
      {inspect ? 'Close zoom' : 'Zoom plot'}
    </button>
    {inspect ? <div className="plot-detail"><ImageCanvas src={src} alt={alt} plot={{ select, active }} /></div>
      : <img src={src} alt={alt} loading="lazy" role="button" tabIndex={0} aria-pressed={active}
        title="Select plot for agent" onClick={select} onKeyDown={e => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select() }
        }} onError={() => { setFailed(true); if (active) clear() }} />}
  </figure>
}

function Output({ output, cell, position }: { output: unknown; cell: number; position: number }) {
  if (!record(output)) return <p>Invalid saved output.</p>
  const data = record(output.data) ? output.data : {}
  const image = raster(data)
  if (image) return <SavedPlot src={image} cell={cell} output={position} />
  if (output.output_type === 'error') {
    const trace = Array.isArray(output.traceback)
      ? output.traceback.filter(line => typeof line === 'string').join('\n') : ''
    const message = trace || [text(output.ename), text(output.evalue)].join(': ')
    return <pre className="error">{message.replace(/\x1b\[[0-9;]*m/g, '')}</pre>
  }
  const plain = output.output_type === 'stream' ? text(output.text) : text(data['text/plain'])
  if (plain) return <pre>{plain}</pre>
  return <p className="muted">Unsupported output. View the notebook source for details.</p>
}

function MarkdownCell({ source, resolve }: { source: string; resolve: Resolve }) {
  const figures = useInlineFigures()
  const html = useMemo(() => {
    try {
      if (source.length <= 256 * 1024) return renderMarkdown(source, resolve)
    } catch { /* Fall back to escaped source. */ }
  }, [source, resolve])
  if (html === undefined) return <pre>{source}</pre>
  return <article {...figures} className="markdown-preview reader-prose" dangerouslySetInnerHTML={{ __html: html }} />
}

function Outputs({ items, index }: { items: unknown[]; index: number }) {
  const [limit, setLimit] = useState(25)
  return <div className="cell-outputs">
    {items.slice(0, limit).map((output, i) => <Output key={i} output={output} cell={index} position={i} />)}
    {items.length > limit && <button onClick={() => setLimit(limit + 25)}>Show more outputs</button>}
  </div>
}

export function Notebook({ cells, resolve }: { cells: Record<string, unknown>[]; resolve: Resolve }) {
  const [showCode, setShowCode] = useState(true)
  const [limit, setLimit] = useState(40)
  return <div className="result-notebook">
    <div className="notebook-caption">
      <span>{cells.length} cells · Saved outputs only</span>
      <button onClick={() => setShowCode(!showCode)}>{showCode ? 'Hide code' : 'Show code'}</button>
    </div>
    {cells.slice(0, limit).map((cell, i) => {
      const source = text(cell.source)
      if (cell.cell_type === 'markdown') return <MarkdownCell key={i} source={source} resolve={resolve} />
      if (cell.cell_type === 'raw') return <pre key={i}>{source}</pre>
      if (cell.cell_type !== 'code') return <p key={i}>Unsupported cell {i + 1}.</p>
      const count = typeof cell.execution_count === 'number' ? cell.execution_count : ' '
      const outputs = Array.isArray(cell.outputs) ? cell.outputs : []
      if (!showCode && !outputs.length) return null
      return <section key={i} aria-label={'Cell ' + (i + 1)} className="result-cell">
        {showCode && <div className="cell-input"><span>In [{count}]</span><pre><code>{source}</code></pre></div>}
        {!!outputs.length && <Outputs items={outputs} index={i} />}
      </section>
    })}
    {cells.length > limit && <button onClick={() => setLimit(limit + 40)}>Show more cells</button>}
  </div>
}
