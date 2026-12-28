import { useLayoutEffect, useRef, useState } from 'react'
import { loadTarget } from './FileSearch'
import type { Evidence, Excerpt } from './evidence'

const limit = 8
type Pin = Evidence & { excerpt: Excerpt }
export type ReadTarget = Awaited<ReturnType<typeof loadTarget>>

// Use every coordinate, including the revision, path and table header mode.
function key(excerpt: Excerpt) {
  return JSON.stringify(excerpt, Object.keys(excerpt).sort())
}

/** Per-tab, in-memory state. The repository picker loads a fresh page. */
export function useComparison() {
  const [pins, setPins] = useState<Pin[]>([])
  const [expanded, setExpanded] = useState(true)
  function add(item: Pin) {
    setPins(items => items.length >= limit || items.some(pin => key(pin.excerpt) === key(item.excerpt))
      ? items : [...items, item])
    setExpanded(true)
  }
  return { pins, setPins, expanded, setExpanded, add }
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

export function ComparisonList({ comparison, onRead, syncError }: {
  comparison: Comparison; onRead: (target: ReadTarget) => void; syncError: boolean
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
      <button onClick={() => setPins([])}>Clear pins</button>
    </div>
    {expanded && <ol>
      {pins.map((item, i) => {
        const { id, path, commit } = item.excerpt
        const location = 'start' in item.excerpt
          ? item.label + ' · offsets ' + item.excerpt.start + '–' + item.excerpt.end : item.label
        return <li key={key(item.excerpt)}>
          <button className="pin-open" onClick={() => void open(item)}
            title={'Open ' + id + ' @ ' + commit + ' · ' + path + ' · ' + location}>
            <span>{i + 1}</span><strong>{id}</strong><code>{commit.slice(0, 10)}</code>
            <span>{path}</span><span>{location}</span>
          </button>
          <button aria-label={'Remove pin ' + (i + 1)} onClick={() => setPins(pins.filter(pin => pin !== item))}>×</button>
        </li>
      })}
    </ol>}
    {error && <div role="alert" className="error">{error}</div>}
  </section>
}
