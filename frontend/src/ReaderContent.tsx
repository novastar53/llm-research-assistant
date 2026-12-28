import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { api, isImagePath, toApiError } from './api'
import { useEvidenceSource, type ReportEvidence } from './evidence'
import { ResultScope } from './resultEvidence'
import { ImageCanvas } from './ImageCanvas'
import { deferred, MarkdownView } from './deferred'
import { isMarkdownPath, resultFormat } from './fileFormats'
import type { FileListing } from './types'

const ResultViewer = deferred('results', () => import('./ResultViewer').then(m => m.ResultViewer))

interface DocumentProps {
  experimentId: string
  path: string
  listing: FileListing
  line?: number
  onEvidence?: ReportEvidence
}

export function figureResolver({ experimentId, listing, path }: DocumentProps) {
  let images: Set<string> | undefined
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
    if (!isImagePath(file)) return
    if (!images) {
      images = new Set()
      for (const entry of listing.files) {
        if (entry.kind === 'file' && isImagePath(entry.path)) images.add(entry.path)
      }
    }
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
  if (source.length > 256 * 1024 || source.split('\n').some(line => line.length > 4000)) return source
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

const SourceDocument = memo(function SourceDocument({ path, source, line, sourceRef }: {
  path: string
  source: string
  line?: number
  sourceRef: React.RefCallback<HTMLElement>
}) {
  const target = useRef<HTMLElement>(null)
  useEffect(() => {
    target.current?.scrollIntoView?.({ block: 'center', inline: 'nearest' })
  }, [source, line])
  // Count lines without allocating an array of every line in a large file.
  let count = 1
  let start = line === 1 ? 0 : -1
  for (let at = source.indexOf('\n'); at !== -1; at = source.indexOf('\n', at + 1)) {
    count++
    if (count === line) start = at + 1
  }
  const lines = count <= 100_000 ? Array.from({ length: count }, (_, i) => i + 1).join('\n') : ''
  if (line !== undefined) {
    if (start < 0 || start >= source.length) return <p role="alert">Line {line} is outside this file.</p>
    const end = source.indexOf('\n', start)
    const row = source.slice(start, end < 0 ? source.length : end)
    return <pre className="reader-code"><span aria-hidden="true">{lines}</span>
      <code ref={sourceRef}>{highlight(source.slice(0, start), path)}<mark ref={target}>{row}</mark>{highlight(
        source.slice(start + row.length), path)}</code></pre>
  }
  return <pre className="reader-code"><span aria-hidden="true">{lines}</span>
    <code ref={sourceRef}>{highlight(source, path)}</code></pre>
})

function TextDocument(props: DocumentProps) {
  const { experimentId, listing, path } = props
  const [source, setSource] = useState<string>()
  const [error, setError] = useState('')
  const { line } = props
  const format = resultFormat(path)
  const [raw, setRaw] = useState(line !== undefined)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const request = format ? api.file(experimentId, path, listing.commit, signal, true)
      : api.file(experimentId, path, listing.commit, signal)
    request.then(file => {
      if (signal.aborted) return
      if (file.commit !== listing.commit || file.path !== path) setError('Unexpected file revision.')
      else setSource(file.content)
    }).catch(err => { if (!signal.aborted) setError(toApiError(err).message) })
    return () => controller.abort()
  }, [experimentId, listing, path, format])

  const markdown = isMarkdownPath(path)
  const sourceRef = useEvidenceSource(props.onEvidence, experimentId, listing.commit, path, source, markdown && !raw)
  const resolveImage = useMemo(() => figureResolver({ experimentId, listing, path }), [experimentId, listing, path])
  if (error) return <p className="reader-message error" role="alert">{error}</p>
  if (source === undefined) return <p className="reader-message" role="status">Loading file…</p>
  if (!source && !line) return <p className="reader-message">This file is empty.</p>
  const content = <SourceDocument source={source} path={path} line={line} sourceRef={sourceRef} />
  if (format && source) return <ResultViewer format={format} source={source} raw={raw} setRaw={setRaw}
    resolveImage={resolveImage} sourceView={content} />
  return <>
    {markdown && <div className="reader-mode">
      <button onClick={() => setRaw(!raw)}>{raw ? 'Rendered' : 'Source'}</button>
    </div>}
    {markdown && !raw ? <MarkdownView source={source} resolve={resolveImage} sourceRef={sourceRef} /> : content}
  </>
}

export const ReaderContent = memo(function ReaderContent(props: DocumentProps) {
  const { experimentId, path, listing } = props
  return <ResultScope id={experimentId} commit={listing.commit} path={path} report={props.onEvidence}>
    {isImagePath(path)
      ? <ImageCanvas src={api.rawFileUrl(experimentId, path, listing.commit)} alt={path} />
      : <TextDocument {...props} />}
  </ResultScope>
})
