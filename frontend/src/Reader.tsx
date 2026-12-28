import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { fileLink } from './workspace'
import type { ReportEvidence } from './evidence'
import { FileTreeList } from './FilePanel'
import { ReaderContent } from './ReaderContent'
import { buildFileTree } from './fileTree'
import type { FileListing } from './types'
import './reader.css'

export interface ReaderSession {
  repository: string
  experimentId: string
  listing: FileListing
  path: string
  line?: number
}

function initialSize() {
  try {
    const size = Number(localStorage.getItem('reader-font-size'))
    if (Number.isInteger(size) && size >= 12 && size <= 30) return size
  } catch { /* Storage is optional. */ }
  return 18
}

function parents(path: string) {
  return path.split('/').slice(0, -1).map((_, i, parts) => parts.slice(0, i + 1).join('/'))
}

export function Reader({ session, onClose, stopFollowing, onEvidence, contextBar }: {
  session: ReaderSession; onClose: () => void; stopFollowing?: () => void
  onEvidence?: ReportEvidence; contextBar?: React.ReactNode
}) {
  const { repository, experimentId, listing } = session
  const dialog = useRef<HTMLDialogElement>(null)
  const currentTab = useRef<HTMLButtonElement>(null)
  const [tabs, setTabs] = useState([session.path])
  const [active, setActive] = useState(session.path)
  const [copied, setCopied] = useState('')
  const [fallback, setFallback] = useState('')
  const line = active === session.path ? session.line : undefined
  const link = fileLink(experimentId, listing.commit, active, line)
  const url = new URL(link, window.location.origin).href
  useEffect(() => {
    const previous = window.location.href
    history.replaceState(null, '', link)
    return () => history.replaceState(null, '', previous)
  }, [link])
  const [expanded, setExpanded] = useState(() => new Set(parents(session.path)))
  const [showTree, setShowTree] = useState(() => window.innerWidth > 760)
  const [full, setFull] = useState(false)
  const [size, setSize] = useState(initialSize)
  const tree = useMemo(() => buildFileTree(listing.files), [listing])

  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  // Removing the focused tab, tree or close button can send keys to the
  // document body. Keep keyboard navigation inside the active document.
  useLayoutEffect(() => {
    const node = dialog.current!
    if (!node.contains(document.activeElement)) {
      node.querySelector<HTMLElement>('.reader-page:not([hidden])')?.focus({ preventScroll: true })
    }
  }, [active, full, showTree, tabs])
  useEffect(() => {
    currentTab.current?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [active, full])
  useEffect(() => {
    try { localStorage.setItem('reader-font-size', String(size)) } catch { /* Optional. */ }
  }, [size])

  function open(path: string) {
    setTabs(prev => prev.includes(path) ? prev : [...prev, path])
    setActive(path)
    setExpanded(prev => new Set([...prev, ...parents(path)]))
    if (window.innerWidth <= 760) setShowTree(false)
  }
  function close(path: string) {
    if (tabs.length === 1) return onClose()
    const remaining = tabs.filter(other => other !== path)
    if (active === path) setActive(remaining[Math.min(tabs.indexOf(path), remaining.length - 1)])
    setTabs(remaining)
  }
  function adjust(change: number) {
    setSize(value => Math.max(12, Math.min(30, value + change)))
  }

  return <dialog ref={dialog} aria-label="File reader" className={full ? 'reader reader--full' : 'reader'}
    onCancel={event => { event.preventDefault(); onClose() }}
    onKeyDown={event => {
      if (event.altKey || event.nativeEvent.isComposing) return
      // Preserve typing and native keyboard controls in the results viewer.
      const control = event.target as HTMLElement
      if (control.closest('input, textarea, select, [contenteditable]')) {
        if (event.key === 'Escape') {
          event.preventDefault()
          control.blur()
        }
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
      } else if (event.ctrlKey || event.metaKey) {
        if (['=', '+', '-'].includes(event.key)) {
          event.preventDefault()
          adjust(event.key === '-' ? -1 : 1)
        }
      } else if (!event.repeat && event.key.toLowerCase() === 'f') {
        event.preventDefault()
        setFull(value => !value)
      }
    }}>
    <header className="reader-bar">
      <button className="reader-back" title="Return to graph (Esc)" onClick={onClose}>← Graph</button>
      {stopFollowing && <button onClick={stopFollowing}>Stop following</button>}
      {!full && <button aria-expanded={showTree} onClick={() => setShowTree(!showTree)}>Files</button>}
      <div className="reader-crumbs">
        <span>{repository}</span><span>{experimentId}</span>
        <code title={listing.commit}>{listing.commit.slice(0, 10)}</code>
        <strong title={active}>{active}</strong>
      </div>
      <button onClick={async () => {
        try {
          await navigator.clipboard.writeText(url)
          setCopied(url)
          setFallback('')
        } catch {
          setFallback(url)
        }
      }}>{copied === url ? 'Link copied' : line ? 'Copy line ' + line + ' link' : 'Copy file link'}</button>
      {fallback === url && <input aria-label="File link" readOnly value={url}
        onFocus={event => event.target.select()} />}
      <div className="reader-size">
        <button aria-label="Decrease text size" disabled={size <= 12} onClick={() => adjust(-1)}>A−</button>
        <button title="Reset text size" onClick={() => setSize(18)}>{size}px</button>
        <button aria-label="Increase text size" disabled={size >= 30} onClick={() => adjust(1)}>A+</button>
      </div>
      <button aria-pressed={full} title="Toggle fullscreen (F)" onClick={() => setFull(!full)}>
        {full ? 'Exit fullscreen' : 'Fullscreen'}
      </button>
    </header>
    <div className="reader-layout">
      {showTree && !full && <aside aria-label="Committed files" className="reader-tree">
        <div className="reader-tree-heading">Files <span>{listing.files.length}</span></div>
        <FileTreeList nodes={tree} selectedPath={active} expandedDirectories={expanded}
          onToggleDirectory={path => setExpanded(prev => {
            const next = new Set(prev)
            if (next.has(path)) next.delete(path)
            else next.add(path)
            return next
          })}
          onOpenFile={entry => open(entry.path)} />
      </aside>}
      <div className="reader-work">
        {!full && <nav className="reader-tabs" aria-label="Open files">
          {tabs.map(path => {
            const name = path.split('/').at(-1)!
            const duplicate = tabs.some(other => other !== path && other.split('/').at(-1) === name)
            return <div key={path} className={active === path ? 'reader-tab is-current' : 'reader-tab'}>
              <button title={path} ref={active === path ? currentTab : null}
                aria-current={active === path ? 'page' : undefined}
                onClick={() => open(path)}>{duplicate ? path : name}</button>
              <button aria-label={`Close ${path}`} onClick={() => close(path)}>×</button>
            </div>
          })}
        </nav>}
        {tabs.map(path => <section key={path} className="reader-page" hidden={active !== path}
          aria-label={path} tabIndex={0} style={{ fontSize: size }}>
          <ReaderContent path={path} listing={listing} experimentId={experimentId}
            onEvidence={active === path ? onEvidence : undefined}
            line={path === session.path ? session.line : undefined} />
        </section>)}
      </div>
    </div>
    {contextBar}
  </dialog>
}
