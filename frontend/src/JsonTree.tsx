import { useState } from 'react'
import { pointerToken, useResultEvidence } from './resultEvidence'
import { NumericLiteral, record } from './results'

const CHUNK = 80

export function JsonTree({ value, label, pointer = '' }: { value: unknown; label?: string; pointer?: string }) {
  const { choose, selected, clear } = useResultEvidence()
  const [expanded, setExpanded] = useState(label === undefined)
  const [count, setCount] = useState(CHUNK)
  const key = label !== undefined && <span className="json-key">{JSON.stringify(label)} </span>
  if (!record(value) && !Array.isArray(value)) {
    return <button className="json-leaf" title="Select JSON value for agent"
      aria-pressed={selected?.type === 'json' && selected.pointer === pointer}
      onClick={() => choose({ type: 'json', pointer }, pointer || 'Root value')}>{key}{label !== undefined && '= '}
      <span className={typeof value === 'string' ? 'syntax-string' : 'syntax-number'}>
        {value instanceof NumericLiteral ? value.text : JSON.stringify(value)}
      </span>
    </button>
  }
  const array = Array.isArray(value)
  const keys = array ? [] : Object.keys(value)
  const size = array ? value.length : keys.length
  return <div>
    <button className="json-branch" aria-expanded={expanded} onClick={() => {
      if (expanded && selected?.type === 'json' && selected.pointer.startsWith(pointer + '/')) clear()
      setExpanded(!expanded)
    }}>
      <span aria-hidden="true">{expanded ? '▾ ' : '▸ '}</span>
      {key}<span>{array ? '[' + size + ']' : '{' + size + '}'}</span>
    </button>
    {expanded && <div className="json-children">
      {Array.from({ length: Math.min(size, count) }, (_, i) =>
        <JsonTree key={i} label={array ? String(i) : keys[i]}
          pointer={pointer + '/' + pointerToken(array ? String(i) : keys[i])} value={array ? value[i] : value[keys[i]]} />)}
      {size > count && <button onClick={() => setCount(count + CHUNK)}>
        Show {Math.min(size - count, CHUNK)} more
      </button>}
    </div>}
  </div>
}
