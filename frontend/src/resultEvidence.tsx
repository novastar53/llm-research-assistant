import { createContext, useContext, useLayoutEffect, type ReactNode } from 'react'
import { api } from './api'
import type { Excerpt, ReportEvidence, ResultSelector } from './evidence'

export const ActiveExcerpt = createContext<Excerpt | undefined>(undefined)

interface Scope {
  id: string
  commit: string
  path: string
  report?: ReportEvidence
}
const FileContext = createContext<Scope | null>(null)

export function ResultScope({ children, id, commit, path, report }: Scope & { children: ReactNode }) {
  // Tabs remain mounted when hidden. Only the active file gets a reporter.
  useLayoutEffect(() => () => report?.(null), [id, commit, path, report])
  return <FileContext.Provider value={{ id, commit, path, report }}>{children}</FileContext.Provider>
}

export function useResultEvidence() {
  const file = useContext(FileContext)
  const current = useContext(ActiveExcerpt)
  const selected = file?.report && current && 'type' in current && current.id === file.id &&
    current.commit === file.commit && current.path === file.path ? current : undefined
  function choose(selector: ResultSelector, label: string, path = file?.path) {
    if (!file?.report || !path) return
    file.report({ label, excerpt: { id: file.id, commit: file.commit, path, ...selector } })
  }
  return { selected, choose, clear: () => file?.report?.(null) }
}

export const pointerToken = (key: string) => key.replace(/~/g, '~0').replace(/\//g, '~1')

/** Only accept raster URLs produced by the committed-file resolver for this revision. */
export function useInlineFigures() {
  const file = useContext(FileContext)
  const { choose } = useResultEvidence()
  function activate(event: React.MouseEvent | React.KeyboardEvent) {
    const image = event.target
    if (!(image instanceof HTMLImageElement) || !file?.report) return
    const path = new URL(image.src).searchParams.get('path')
    if (!path || image.getAttribute('src') !== api.rawFileUrl(file.id, path, file.commit)) return
    event.preventDefault()
    choose({ type: 'image' }, 'Figure', path)
  }
  return {
    onClick: activate,
    onKeyDown: (event: React.KeyboardEvent) => {
      if (event.key === 'Enter' || event.key === ' ') activate(event)
    },
  }
}
