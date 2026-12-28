import { useLayoutEffect, useRef, useState } from 'react'
import { loadTarget } from './FileSearch'
import type { Evidence, PinnedExcerpt } from './evidence'
import { fileLink, route } from './workspace'

const limit = 8
type Pin = Evidence & { excerpt: PinnedExcerpt }
export type ReadTarget = Awaited<ReturnType<typeof loadTarget>>

// Use every coordinate, including the revision, path and table header mode.
function key(excerpt: PinnedExcerpt) {
  return JSON.stringify(excerpt, Object.keys(excerpt).sort())
}

// Shared across configured aliases in this tab. Standalone servers can serve
// different directories at the same URL and must never inherit these pins.
const storageKey = 'explorer:comparison:v1'

function validPin(pin: Pin) {
  const e = pin?.excerpt
  if (!e || typeof pin.label !== 'string' || pin.label.length > 4096 ||
    typeof e.alias !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(e.alias) ||
    typeof e.id !== 'string' || !/^[a-z0-9][a-z0-9-]{0,63}$/.test(e.id) ||
    typeof e.commit !== 'string' || !/^[a-f0-9]{40}(?:[a-f0-9]{24})?$/.test(e.commit) ||
    typeof e.path !== 'string' || !e.path || e.path.length > 4096) return false
  // Only restore selector fields. Never forward cached result data to the API.
  const fields = ['alias', 'id', 'commit', 'path']
  if ('start' in e) {
    if (!Number.isSafeInteger(e.start) || !Number.isSafeInteger(e.end) ||
      e.start < 0 || e.end <= e.start || e.end - e.start > 16384 ||
      !pin.line || !Number.isSafeInteger(pin.line) || pin.line < 1) return false
    fields.push('start', 'end')
  } else {
    if (pin.line !== undefined) return false
    fields.push('type')
    switch (e.type) {
      case 'image': break
      case 'row':
        if (!Number.isSafeInteger(e.record) || e.record < 1 || e.record > 100001 || typeof e.header !== 'boolean') return false
        fields.push('record', 'header')
        break
      case 'json':
        if (typeof e.pointer !== 'string' || e.pointer.length > 4096) return false
        fields.push('pointer')
        break
      case 'plot':
        if (!Number.isSafeInteger(e.cell) || !Number.isSafeInteger(e.output) ||
          e.cell < 0 || e.cell >= 200000 || e.output < 0 || e.output >= 200000 ||
          !['image/png', 'image/jpeg'].includes(e.mime)) return false
        fields.push('cell', 'output', 'mime')
        break
      default: return false
    }
  }
  return Object.keys(e).every(field => fields.includes(field))
}

function restorePins(): Pin[] {
  if (!route.alias) return []
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey) ?? '[]')
    if (Array.isArray(saved) && saved.length <= limit && saved.every(validPin) &&
      new Set(saved.map(item => key(item.excerpt))).size === saved.length) return saved
  } catch { /* Private browsing or invalid session data. */ }
  return []
}

export function useComparison() {
  const [pins, setPins] = useState(restorePins)
  const [temporary, setTemporary] = useState(false)
  const [expanded, setExpanded] = useState(true)
  useLayoutEffect(() => {
    if (!route.alias) return
    try {
      if (pins.length) sessionStorage.setItem(storageKey, JSON.stringify(pins))
      else sessionStorage.removeItem(storageKey)
      setTemporary(false)
    } catch {
      try { sessionStorage.removeItem(storageKey) } catch { /* Storage disabled. */ }
      setTemporary(true)
    }
  }, [pins])
  useLayoutEffect(() => {
    if (!route.alias) return
    // A page restored by Back/Forward may still hold an older comparison.
    function restore(event: PageTransitionEvent) {
      if (event.persisted) setPins(restorePins())
    }
    window.addEventListener('pageshow', restore)
    return () => window.removeEventListener('pageshow', restore)
  }, [])
  function add(item: Pin) {
    setPins(items => items.length >= limit || items.some(pin => key(pin.excerpt) === key(item.excerpt))
      ? items : [...items, item])
    setExpanded(true)
  }
  return { pins, setPins, expanded, setExpanded, add, temporary }
}

type Comparison = ReturnType<typeof useComparison>

export function PinButton({ comparison, item, enabled }: {
  comparison: Comparison; item: Pin; enabled: boolean
}) {
  const index = comparison.pins.findIndex(pin => key(pin.excerpt) === key(item.excerpt))
  const full = comparison.pins.length >= limit
  return <button className="pin-evidence" disabled={!enabled || index >= 0 || full}
    title={full ? 'Remove a pin before adding another' : 'Keep this evidence while browsing other experiments'}
    onMouseDown={event => event.preventDefault()} onClick={() => comparison.add(item)}>
    {index >= 0 ? 'Pinned · ' + (index + 1) : full ? 'Pin limit reached' : 'Pin for comparison'}
  </button>
}

export function ComparisonList({ comparison, repositories, onRead, syncError }: {
  comparison: Comparison; repositories: string[]; onRead: (target: ReadTarget) => void; syncError: boolean
}) {
  const { pins, setPins, expanded, setExpanded } = comparison
  const pending = useRef<AbortController | null>(null)
  const [error, setError] = useState('')
  useLayoutEffect(() => {
    setError('')
    return () => pending.current?.abort()
  }, [pins])

  async function open({ excerpt: { id, path, commit }, line }: Pin) {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    setError('')
    try {
      const file = await loadTarget({ experiment_id: id, path, commit, line }, controller.signal)
      if (!controller.signal.aborted) onRead(file)
    } catch {
      if (!controller.signal.aborted) setError('Cannot open ' + id + ' at ' + commit.slice(0, 10) + '. Check the revision.')
    }
  }

  if (!pins.length) return null
  return <section className="comparison" aria-label="Pinned evidence">
    <div className="comparison-tools">
      <button aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? '▾' : '▸'} Pinned for comparison · {pins.length}/{limit}
      </button>
      {syncError && <span role="status">Pins out of sync. Retrying…</span>}
      {comparison.temporary && <span role="status">Storage unavailable. Pins will be lost on reload or switch.</span>}
      <button onClick={() => setPins([])}>Clear pins</button>
    </div>
    {expanded && <ol>
      {pins.map((item, i) => {
        const { alias, id, path, commit } = item.excerpt
        const location = 'start' in item.excerpt
          ? item.label + ' · offsets ' + item.excerpt.start + '–' + item.excerpt.end : item.label
        const title = 'Open ' + (alias ? alias + '/' : '') + id + ' @ ' + commit + ' · ' + path + ' · ' + location
        const foreign = !!alias && alias !== route.alias
        const missing = foreign && repositories.length > 0 && !repositories.includes(alias)
        const details = <>
          <span>{i + 1}</span><strong>{alias && <small>{alias}</small>}{id}</strong>
          <code>{commit.slice(0, 10)}</code><span>{path}</span><span>{location}</span>
        </>
        return <li key={key(item.excerpt)}>
          {foreign && !missing
            ? <a className="pin-open" title={title}
                href={fileLink(id, commit, path, item.line, alias)}>{details}</a>
            : <button className="pin-open" disabled={missing} title={title}
                onClick={() => void open(item)}>{details}</button>}
          {missing && <span role="alert">Repository unavailable. Remove this pin.</span>}
          <button aria-label={'Remove pin ' + (i + 1)} onClick={() => setPins(pins.filter(pin => pin !== item))}>×</button>
        </li>
      })}
    </ol>}
    {error && <div role="alert" className="error">{error}</div>}
  </section>
}
