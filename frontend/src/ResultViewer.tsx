import { useState, type ReactNode } from 'react'

import { useResultEvidence } from './resultEvidence'
import { JsonTree } from './JsonTree'
import { Notebook } from './Notebook'
import { ResultTable } from './ResultTable'
import type { parseResult } from './results'
import './results.css'

interface Props {
  format: string
  result: ReturnType<typeof parseResult>
  raw: boolean
  setRaw: (raw: boolean) => void
  sourceView: ReactNode
  resolveImage: (path: string) => string | undefined
}

export function ResultViewer({ format, result, raw, setRaw, sourceView, resolveImage }: Props) {
  const { clear } = useResultEvidence()
  const [tree, setTree] = useState(false)
  const failed = result.kind === 'error'
  const table = (result.kind === 'json' || result.kind === 'table') && result.grid
  const treeMode = result.kind === 'json' && (tree || !table)
  return <div className="result-viewer">
    <div className="result-toolbar">
      <strong>{format === 'ipynb' ? 'Jupyter notebook' : format.toUpperCase()}</strong>
      <div role="group" aria-label="Result view">
        {table && <button aria-pressed={!raw && !treeMode}
          onClick={() => { clear(); setTree(false); setRaw(false) }}>Table</button>}
        {result.kind === 'json' && <button aria-pressed={!raw && treeMode}
          onClick={() => { clear(); setTree(true); setRaw(false) }}>Tree</button>}
        {result.kind === 'notebook' && <button aria-pressed={!raw}
          onClick={() => { clear(); setRaw(false) }}>Notebook</button>}
        <button aria-pressed={raw || failed} onClick={() => { clear(); setRaw(true) }}>Source</button>
      </div>
    </div>
    {failed && <p role="alert" className="result-warning">{result.message} Showing original source.</p>}
    {raw || failed ? <div className="result-source">{sourceView}</div> :
      result.kind === 'notebook' ? <Notebook cells={result.cells} resolve={resolveImage} /> :
      result.kind === 'json' && treeMode ? <div className="result-tree"><JsonTree value={result.value} /></div> :
      table && <ResultTable grid={table} delimited={result.kind === 'table'}
        records={result.kind === 'json' && Array.isArray(result.value) ? result.value : undefined} />}
  </div>
}
