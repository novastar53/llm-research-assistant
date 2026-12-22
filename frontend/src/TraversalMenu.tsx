import { useLayoutEffect, useRef } from 'react'
import { operations, traversalOptions } from './traversal'
import type { Operation } from './traversal'
import type { Graph } from './types'

export interface MenuPosition {
  anchor: string | null
  x: number
  y: number
}

interface Props extends MenuPosition {
  graph: Graph
  included: ReadonlySet<string>
  close: () => void
  apply: (ids: ReadonlySet<string>, focus: string | null) => void
}

export function TraversalMenu({ anchor, x, y, graph, included, close, apply }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const { local, global } = traversalOptions(graph, anchor, included)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    const { width, height } = dialog.getBoundingClientRect()
    dialog.style.left = Math.max(8, Math.min(x, innerWidth - width - 8)) + 'px'
    dialog.style.top = Math.max(8, Math.min(y, innerHeight - height - 8)) + 'px'
    return () => dialog.close()
  }, [x, y])

  function choices(group: Partial<Record<Operation, Set<string>>>, relative: boolean) {
    return (Object.keys(group) as Operation[]).map(key => {
      const ids = group[key]!
      const disabled = relative ? ids.size === 1 : key === 'clear' && !included.size
      return (
        <button key={key} disabled={disabled} onClick={() => {
          apply(ids, anchor && ids.has(anchor) ? anchor : null)
          close()
        }}>
          {operations[key]} <span aria-hidden="true">{ids.size}</span>
        </button>
      )
    })
  }

  return (
    <dialog ref={ref} className="traversal-menu" aria-label="Graph selection"
      onCancel={close} onClick={event => { if (event.target === event.currentTarget) close() }}>
      <div>
        {local && <>
          <strong>{anchor}</strong>
          <p>Includes this experiment. Uses current graph relationships.</p>
          {choices(local, true)}
          <hr />
        </>}
        {choices(global, false)}
        <button onClick={close}>Cancel</button>
      </div>
    </dialog>
  )
}
