import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { api, isImagePath, toApiError } from './api'
import { isMarkdownPath, renderMarkdown } from './markdown'
import type { FileListing } from './types'

interface DocumentProps {
  experimentId: string
  path: string
  listing: FileListing
  line?: number
}

export function figureResolver({ experimentId, listing, path }: DocumentProps) {
  const images = new Set(listing.files.filter(file => file.kind === 'file' && isImagePath(file.path))
    .map(file => file.path))
  return (src: string) => {
    let relative: string
    try { relative = decodeURIComponent(src.split(/[?#]/)[0]) } catch { return }
    if (!relative || /^(?:[a-z][\w+.-]*:|\/)/i.test(relative) || relative.includes('\\')) return
    const parts = path.split('/').slice(0, -1)
    for (const part of relative.split('/')) {
      if (part === '..') {
        if (!parts.length) return
        parts.pop()
      } else if (part && part !== '.') parts.push(part)
    }
    const file = parts.join('/')
    if (images.has(file)) return api.rawFileUrl(experimentId, file, listing.commit)
  }
}

// Lightweight lexical coloring. Render every token as text and bound the DOM
// cost for minified files. The line gutter is separate from copyable source.
const strings = /"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'/
const words = /\b(?:as|async|await|break|case|class|const|continue|def|elif|else|except|export|false|False|finally|for|from|function|if|import|in|interface|let|None|null|of|pass|raise|return|struct|true|True|try|type|var|while|with|yield)\b/
const numbers = /\b\d+(?:\.\d+)?\b/

function highlight(source: string, path: string) {
  if (!/\.(?:py|[cm]?[tj]sx?|json|ya?ml|toml|sh|rs|c|cpp|go|java|jl)$/i.test(path)) return source
  if (source.split('\n').some(line => line.length > 4000)) return source
  const comment = /\.(py|ya?ml|toml|sh|jl)$/i.test(path) ? /#.*/ : /\/\/.*/
  const tokens = new RegExp([comment, strings, words, numbers].map(item => item.source).join('|'), 'g')
  const parts = []
  let start = 0
  for (const match of source.matchAll(tokens)) {
    const token = match[0]
    const index = match.index!
    const kind = /^[#/]/.test(token) ? 'comment' : /^["']/.test(token) ? 'string'
      : /^\d/.test(token) ? 'number' : 'keyword'
    parts.push(source.slice(start, index), <span key={index} className={'syntax-' + kind}>{token}</span>)
    start = index + token.length
    if (parts.length > 20000) return source
  }
  return [...parts, source.slice(start)]
}

function TextDocument(props: DocumentProps) {
  const { experimentId, listing, path } = props
  const [source, setSource] = useState<string>()
  const [error, setError] = useState('')
  const { line } = props
  const [raw, setRaw] = useState(line !== undefined)
  const target = useRef<HTMLElement>(null)
  useEffect(() => {
    target.current?.scrollIntoView?.({ block: 'center', inline: 'nearest' })
  }, [source, line, raw])
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    api.file(experimentId, path, listing.commit, signal).then(file => {
      if (signal.aborted) return
      if (file.commit !== listing.commit || file.path !== path) setError('Unexpected file revision.')
      else setSource(file.content)
    }).catch(err => { if (!signal.aborted) setError(toApiError(err).message) })
    return () => controller.abort()
  }, [experimentId, listing, path])

  const markdown = isMarkdownPath(path)
  const content = useMemo(() => {
    if (source === undefined) return null
    if (markdown && !raw) {
      const html = renderMarkdown(source, figureResolver({ experimentId, listing, path }))
      return <article className="markdown-preview reader-prose" dangerouslySetInnerHTML={{ __html: html }} />
    }
    const rows = source.split('\n')
    const lines = rows.map((_, i) => i + 1).join('\n')
    if (line !== undefined) {
      const start = rows.slice(0, line - 1).reduce((n, row) => n + row.length + 1, 0)
      if (start >= source.length) return <p role="alert">Line {line} is outside this file.</p>
      const row = rows[line - 1]
      return <pre className="reader-code"><span aria-hidden="true">{lines}</span>
        <code>{highlight(source.slice(0, start), path)}<mark ref={target}>{row}</mark>{highlight(
          source.slice(start + row.length), path)}</code></pre>
    }
    return <pre className="reader-code"><span aria-hidden="true">{lines}</span>
      <code>{highlight(source, path)}</code></pre>
  }, [source, raw, markdown, experimentId, listing, path, line])

  if (error) return <p className="reader-message error" role="alert">{error}</p>
  if (source === undefined) return <p className="reader-message" role="status">Loading file…</p>
  if (!source && !line) return <p className="reader-message">This file is empty.</p>
  return <>
    {markdown && <div className="reader-mode">
      <button onClick={() => setRaw(!raw)}>{raw ? 'Rendered' : 'Source'}</button>
    </div>}
    {content}
  </>
}

function ImageDocument({ path, listing, experimentId }: DocumentProps) {
  const [zoom, setZoom] = useState(1)
  const [failed, setFailed] = useState(false)
  const [width, setWidth] = useState(0)
  const area = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number }>()
  function resize(next: number) {
    const view = area.current!
    if (zoom === 1) setWidth(view.querySelector('img')!.clientWidth)
    const ratio = next / zoom
    const left = next === 1 ? 0 : (view.scrollLeft + view.clientWidth / 2) * ratio - view.clientWidth / 2
    const top = next === 1 ? 0 : (view.scrollTop + view.clientHeight / 2) * ratio - view.clientHeight / 2
    setZoom(next)
    requestAnimationFrame(() => view.scrollTo(left, top))
  }
  if (failed) return <p className="reader-message error" role="alert">Unable to load this image at the selected commit.</p>
  return <div className="reader-image">
    <div ref={area} className="reader-canvas" onPointerDown={event => {
      const view = event.currentTarget
      view.setPointerCapture(event.pointerId)
      drag.current = { x: view.scrollLeft + event.clientX, y: view.scrollTop + event.clientY }
    }} onPointerMove={event => {
      if (drag.current) event.currentTarget.scrollTo(drag.current.x - event.clientX, drag.current.y - event.clientY)
    }} onLostPointerCapture={() => { drag.current = undefined }}>
      <img src={api.rawFileUrl(experimentId, path, listing.commit)} alt={path} draggable={false}
        onError={() => setFailed(true)} onLoad={event => setWidth(event.currentTarget.clientWidth || event.currentTarget.naturalWidth)}
        style={zoom === 1 ? {} : { width: width * zoom, maxWidth: 'none', maxHeight: 'none' }} />
    </div>
    <div className="reader-zoom">
      <button disabled={!width || zoom <= 1} aria-label="Zoom out" onClick={() => resize(zoom / 2)}>−</button>
      <button onClick={() => resize(1)}>Fit</button>
      <button disabled={!width || zoom >= 8} aria-label="Zoom in" onClick={() => resize(zoom * 2)}>+</button>
    </div>
  </div>
}

export const ReaderContent = memo(function ReaderContent(props: DocumentProps) {
  return isImagePath(props.path) ? <ImageDocument {...props} /> : <TextDocument {...props} />
})
