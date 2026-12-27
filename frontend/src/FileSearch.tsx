import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { api, isImagePath, toApiError } from './api'
import type { ReaderSession } from './Reader'
import type { useExplorerSearch } from './search'
import type { SearchHit } from './types'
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
  reading: boolean
  query: string
  change: (value: string) => void
  results: ReturnType<typeof useExplorerSearch>
  onRead: (target: Target) => void
  onExperiment: (id: string) => void
  onGraph: () => void
}

function highlight(text: string, phrase: string) {
  if (!phrase) return text
  const i = text.toLocaleLowerCase().indexOf(phrase.toLocaleLowerCase())
  if (i < 0) return text
  return <>{text.slice(0, i)}<mark>{text.slice(i, i + phrase.length)}</mark>{text.slice(i + phrase.length)}</>
}

export function ExplorerSearch({ reading, query, change, results, onRead, onExperiment, onGraph }: Props) {
  const [open, setOpen] = useState(false)
  const [opening, setOpening] = useState(false)
  const [error, setError] = useState('')
  const container = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const pending = useRef<AbortController>()
  const { phrase, experiments, data, fileQuery, pending: searching, fileError } = results

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (!(event.metaKey || event.ctrlKey) || event.altKey || event.key.toLowerCase() !== 'k') return
      event.preventDefault()
      setOpen(true)
      input.current?.select()
    }
    function outside(event: PointerEvent) {
      if (!container.current?.contains(event.target as Node)) setOpen(false)
    }
    window.addEventListener('keydown', shortcut)
    document.addEventListener('pointerdown', outside)
    return () => {
      window.removeEventListener('keydown', shortcut)
      document.removeEventListener('pointerdown', outside)
    }
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    const node = dialog.current
    node?.showModal()
    input.current?.focus()
    if (node) input.current?.select()
    return () => node?.close()
  }, [open, reading])

  useLayoutEffect(() => {
    setError('')
    setOpening(false)
    return () => pending.current?.abort()
  }, [open, results.eligible])

  function dismiss() {
    setOpen(false)
    input.current?.blur()
  }
  async function read(hit: SearchHit) {
    pending.current?.abort()
    pending.current = new AbortController()
    const { signal } = pending.current
    setError('')
    setOpening(true)
    try {
      const target = await loadTarget(hit, signal)
      if (signal.aborted) return
      dismiss()
      onRead(target)
    } catch (err) {
      if (!signal.aborted) setError(toApiError(err).message)
    } finally {
      if (!signal.aborted) setOpening(false)
    }
  }

  const hits = data?.hits ?? []
  const content = <div className="explorer-search" ref={container}
    onBlur={event => {
      if (!reading && event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) dismiss()
    }}
    onKeyDown={event => {
      if (event.nativeEvent.isComposing) return
      if (event.key === 'Escape' && open) {
        event.preventDefault()
        dismiss()
      } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        const items = [...event.currentTarget.querySelectorAll<HTMLElement>('input, [data-result]')]
        const index = items.indexOf(event.target as HTMLElement)
        items[(Math.max(0, index) + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus()
      } else if (event.key === 'Enter' && event.target === input.current) {
        event.preventDefault()
        event.currentTarget.querySelector<HTMLElement>('[data-result]')?.click()
      }
    }}>
    <div className="search-field">
      <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
        <circle cx="8" cy="8" r="6" /><path d="m12.5 12.5 5.5 5.5" />
      </svg>
      <input ref={input} type="search" maxLength={512} aria-label="Search experiments and files"
        aria-keyshortcuts="Meta+k Control+k" placeholder="Search experiments and files"
        autoComplete="off" spellCheck={false} value={query}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)}
        onChange={event => { setOpen(true); change(event.target.value) }} />
      {query ? <button aria-label="Clear search" onClick={() => {
        change('')
        input.current?.focus()
      }}>×</button> : <kbd title="⌘K or Ctrl+K">{/Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K'}</kbd>}
      {reading && <button onClick={dismiss}>Close</button>}
    </div>
    {open && <div className="search-dropdown" role="region" aria-label="Search results">
      {!query.trim() ? <div className="search-hints">
        <strong>Search this repository</strong>
        <p>Find experiments by title, ID, tag or description and search committed text.</p>
        <div>{['type:experiment', 'type:file', 'file:*.py', 'status:completed', 'tag:'].map(token =>
          <button key={token} onClick={() => {
            change(token + (token.endsWith(':') ? '' : ' '))
            input.current?.focus()
          }}>{token}</button>)}</div>
      </div> : results.error ? <p role="alert">{results.error}</p> : <>
        <div key={query} className="search-groups">
          {!results.filesOnly && <section aria-label="Experiment matches">
            <h3>Experiments <span>{experiments.length}</span></h3>
            {experiments.map(({ manifest: { id, title, description } }) => {
              const i = phrase ? description.toLocaleLowerCase().indexOf(phrase.toLocaleLowerCase()) : -1
              return <button key={id} data-result="experiment" onClick={() => { dismiss(); onExperiment(id) }}>
                <strong>{highlight(title, phrase)}</strong>
                <code>{highlight(id, phrase)}</code>
                {i >= 0 && <small>{i > 48 && '…'}{highlight(description.slice(Math.max(0, i - 48),
                  i + phrase.length + 80), phrase)}</small>}
              </button>
            })}
          </section>}
          {fileQuery && <section aria-label="File matches">
            <h3>Files <span>{searching ? 'Searching…' : fileError ? 'Unavailable' :
              (data && data.total > hits.length ? hits.length + ' of ' : '') + (data?.total ?? 0) + ' lines'}</span></h3>
            {fileError && <p role="alert">{fileError} <button onClick={results.retry}>Retry</button></p>}
            {data?.incomplete && <p role="status">Partial search. Narrow the query with filters.</p>}
            {hits.map(hit => <a key={hit.url} href={hit.url} data-result="file"
              onClick={e => {
                if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return
                e.preventDefault()
                void read(hit)
              }}>
              <span><strong>{hit.experiment_id}</strong> · {hit.path}:{hit.line}
                <code title={hit.commit}>{hit.commit.slice(0, 10)}</code></span>
              <code>{hit.before}<mark>{hit.match}</mark>{hit.after}</code>
            </a>)}
          </section>}
        </div>
        {error && <p role="alert">{error}</p>}
        <div className="search-summary">
          <span role="status">{opening ? 'Opening file…' : searching ? 'Searching files…' :
            results.matches.size ? results.matches.size + (results.matches.size === 1 ? ' experiment' : ' experiments') :
              fileError || data?.incomplete ? 'Search incomplete' : 'No matches'}</span>
          <button onClick={() => { dismiss(); onGraph() }}>Show on graph</button>
        </div>
      </>}
    </div>}
  </div>

  if (!reading) return content
  return open ? <dialog ref={dialog} className="reader-search" aria-label="Search experiments and files"
    onCancel={event => { event.preventDefault(); dismiss() }}>{content}</dialog> : null
}
