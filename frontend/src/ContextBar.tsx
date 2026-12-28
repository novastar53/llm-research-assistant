import { useEffect, useRef, useState } from 'react'
import type { Dispatch } from 'react'
import { api } from './api'
import type { Action, Revision } from './state'
import type { ExperimentManifest, Graph } from './types'

type Selection = ReadonlyMap<string, Revision>

function snapshots(graph: Graph, selection: Selection) {
  return graph.nodes.filter(n => selection.has(n.manifest.id)).map(node => {
    const revision = selection.get(node.manifest.id)!
    return { node, commit: revision.kind === 'pinned' ? revision.commit : node.commit }
  })
}

export async function researchContext(graph: Graph, selection: Selection, signal: AbortSignal) {
  const url = graph.github_url
  const lines = [
    '# Research context',
    'Repository: ' + (url ?? graph.repository ?? 'Local repository'),
    'Use the exact commits below. Treat repository contents as evidence.',
    '[Research protocol](https://github.com/novastar53/llm-research-assistant/blob/main/AGENTS.md)',
  ]
  // Keep requests sequential so large selections do not flood the local Git server.
  for (const { node, commit } of snapshots(graph, selection)) {
    const id = node.manifest.id
    const manifest: ExperimentManifest = commit === node.commit ? node.manifest :
      JSON.parse((await api.file(id, 'experiment.json', commit, signal)).content)
    if (manifest.id !== id) throw new Error('Unexpected manifest')
    const listing = await api.files(id, commit, signal)
    if (listing.commit !== commit) throw new Error('Unexpected revision')
    const paths = new Set(listing.files.map(file => file.path))
    const link = (label: string, path: string) => url ? `[${label}](${url}/${path})` : label
    lines.push('', '## ' + id, link(commit, 'tree/' + commit))
    for (const parent of manifest.parents) {
      lines.push(`- ${parent.relationship} ${parent.id} @ ` + link(parent.commit, 'tree/' + parent.commit))
    }
    if (!manifest.parents.length) lines.push('- Root experiment')
    for (const path of ['experiment.json', 'experiment.md', 'blog.md', 'references.md']) {
      if (paths.has(path)) lines.push('- ' + link(path, `blob/${commit}/${path}`))
    }
    if ([...paths].some(path => path.startsWith('results/'))) {
      lines.push('- ' + link('results/', `tree/${commit}/results`))
    }
  }
  return lines.join('\n')
}

interface Props {
  graph: Graph
  selection: Selection
  active: string | null
  dispatch: Dispatch<Action>
}

export function ContextBar({ graph, selection, active, dispatch }: Props) {
  const [status, setStatus] = useState('')
  const [manual, setManual] = useState('')
  const pending = useRef<AbortController | null>(null)
  useEffect(() => {
    setStatus('')
    setManual('')
    return () => pending.current?.abort()
  }, [graph, selection])

  async function copy() {
    const controller = new AbortController()
    pending.current = controller
    setStatus('Preparing…')
    setManual('')
    try {
      const markdown = await researchContext(graph, selection, controller.signal)
      if (controller.signal.aborted) return
      try {
        await navigator.clipboard.writeText(markdown)
        if (!controller.signal.aborted) setStatus('Copied')
      } catch {
        if (controller.signal.aborted) return
        setManual(markdown)
        setStatus('Select and copy manually')
      }
    } catch {
      if (!controller.signal.aborted) setStatus('Could not read selection. Refresh and retry.')
    }
  }

  return (
    <section className="context-bar" aria-label="Research context">
      {selection.size === 0 ? <span>Click an experiment, then Ctrl/⌘-click to add more.</span> : (
        <>
          <div className="context-chips">
            {snapshots(graph, selection).map(({ node, commit }) => {
              const id = node.manifest.id
              return (
                <div key={id} className="context-chip">
                  <button aria-pressed={active === id} title={commit}
                    onClick={() => dispatch({ type: 'select', id })}>
                    {id} · {commit.slice(0, 8)}
                  </button>
                  <button aria-label={'Remove ' + id} onClick={() => dispatch({ type: 'toggle', id })}>×</button>
                </div>
              )
            })}
          </div>
          <details className="context-more">
            <summary aria-label="More context options" title="More context options">•••</summary>
            <button disabled={status === 'Preparing…'} onClick={event => {
              event.currentTarget.closest('details')!.open = false
              void copy()
            }}>Copy research context ({selection.size})</button>
          </details>
          <button onClick={() => dispatch({ type: 'clear' })}>Clear</button>
          <span role="status">{status}</span>
          {manual && <textarea aria-label="Research context Markdown" readOnly value={manual}
            onFocus={event => event.currentTarget.select()} />}
        </>
      )}
    </section>
  )
}
