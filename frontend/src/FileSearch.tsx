import { useLayoutEffect, useRef, useState } from 'react'

import { api, isImagePath, toApiError } from './api'
import type { ReaderSession } from './Reader'
import type { SearchHit, SearchResults } from './types'
import './fileSearch.css'

type Target = Omit<ReaderSession, 'repository'>

export async function loadTarget(
  { experiment_id: experimentId, commit, path, line }: {
    experiment_id: string; commit: string; path: string; line?: number
  }, signal?: AbortSignal,
): Promise<Target> {
  const listing = await api.files(experimentId, commit, signal)
  if (listing.commit !== commit ||
    !listing.files.some(file => file.kind === 'file' && file.path === path)) {
    throw new Error('File unavailable at the requested revision.')
  }
  if (line && isImagePath(path)) throw new Error('Image links cannot specify a line.')
  return { experimentId, listing, path, line }
}

interface Props {
  open: boolean
  onClose: () => void
  onRead: (target: Target) => void
  onMatches: (ids: string[] | null) => void
  onGraph: () => void
}

export function FileSearch({ open, onClose, onRead, onMatches, onGraph }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const pending = useRef<AbortController>()
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SearchResults>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  useLayoutEffect(() => {
    if (!open) return
    const node = dialog.current!
    node.showModal()
    input.current?.select()
    setBusy('')
    return () => {
      pending.current?.abort()
      node.close()
    }
  }, [open])

  async function run(hit?: SearchHit) {
    pending.current?.abort()
    pending.current = new AbortController()
    const { signal } = pending.current
    setError('')
    setBusy(hit ? 'Opening file…' : 'Searching experiment files…')
    try {
      if (hit) {
        const target = await loadTarget(hit, signal)
        if (!signal.aborted) onRead(target)
      } else {
        setResults(undefined)
        onMatches(null)
        const data = await api.searchFiles(query, signal)
        if (!signal.aborted) {
          setResults(data)
          onMatches(data.total ? data.experiments : null)
        }
      }
    } catch (err) {
      if (!signal.aborted) setError(toApiError(err).message)
    } finally {
      if (!signal.aborted) setBusy('')
    }
  }

  if (!open) return null
  return <dialog ref={dialog} className="file-search" aria-label="Search experiment files"
    onCancel={e => { e.preventDefault(); onClose() }}>
    <form onSubmit={e => { e.preventDefault(); if (query.trim()) void run() }}>
      <input ref={input} type="search" aria-label="Find text in files" maxLength={512}
        placeholder="Search committed files…" value={query}
        onChange={e => {
          pending.current?.abort()
          setQuery(e.target.value)
          setBusy('')
          setResults(undefined)
          setError('')
          onMatches(null)
        }} />
      <button disabled={!!busy || !query.trim()}>Search</button>
      <button type="button" onClick={onClose}>Close</button>
    </form>
    <p>Each experiment’s latest commit · Try <code>file:*.py encode</code> or <code>status:completed perplexity</code></p>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p role="status">{busy}</p>}
    {results && <>
      <div className="file-search-summary" role="status">
        <span>{results.total ? results.hits.length + ' of ' + results.total +
          ' lines · Experiments matching: ' + results.experiments.length : 'No matching lines.'}
          {results.incomplete && <strong> Partial search. Narrow the query with filters.</strong>}
        </span>
        {!!results.total && <button onClick={() => {
          onMatches(results.experiments)
          onGraph()
        }}>Show on graph</button>}
      </div>
      <div className="file-search-list">
        {results.hits.map(hit => <a key={hit.url} href={hit.url}
          onClick={e => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return
            e.preventDefault()
            void run(hit)
          }}>
          <span><strong>{hit.experiment_id}</strong> · {hit.path}:{hit.line}
            <code title={hit.commit}>{hit.commit.slice(0, 10)}</code></span>
          <code>{hit.before}<mark>{hit.match}</mark>{hit.after}</code>
        </a>)}
      </div>
    </>}
  </dialog>
}
