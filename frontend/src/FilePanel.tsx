import { useEffect, useMemo, useRef, useState } from 'react'

import { api, isAbortError, isImagePath, toApiError } from './api'
import { buildFileTree, directoryPaths } from './fileTree'
import { useEvidenceSource, type ReportEvidence } from './evidence'
import { isMarkdownPath } from './fileFormats'
import { MarkdownView } from './deferred'
import type { FileRequest, Revision } from './state'
import type { ApiError, FileEntry, FileKind, FileListing, TextFile } from './types'
import type { FileTreeNode } from './fileTree'

interface FilePanelProps {
  experimentId: string
  revision: Revision
  requestedFile?: FileRequest | null
  onRead?: (listing: FileListing, path: string) => void
  onEvidence?: ReportEvidence
}

interface FileTreeListProps {
  nodes: FileTreeNode[]
  expandedDirectories: Set<string>
  onToggleDirectory: (path: string) => void
  onOpenFile: (entry: FileEntry) => void
  onPreview?: (entry: FileEntry) => void
  selectedPath: string | null
  depth?: number
}

export function FileTreeList({
  nodes,
  expandedDirectories,
  onToggleDirectory,
  onOpenFile,
  onPreview,
  selectedPath,
  depth = 0,
}: FileTreeListProps) {
  return (
    <ul className="file-tree" role={depth === 0 ? 'tree' : 'group'}>
      {nodes.map((node) => {
        const paddingLeft = `${8 + depth * 16}px`
        if (node.kind === 'directory') {
          const expanded = expandedDirectories.has(node.path)
          return (
            <li key={node.path} role="treeitem" aria-expanded={expanded}>
              <button
                className="file-tree__directory"
                style={{ paddingLeft }}
                onClick={() => onToggleDirectory(node.path)}
              >
                <span className="file-tree__chevron" aria-hidden="true">
                  {expanded ? '▾' : '▸'}
                </span>
                {node.name}
              </button>
              {expanded && (
                <FileTreeList
                  nodes={node.children}
                  expandedDirectories={expandedDirectories}
                  onToggleDirectory={onToggleDirectory}
                  onOpenFile={onOpenFile}
                  onPreview={onPreview}
                  selectedPath={selectedPath}
                  depth={depth + 1}
                />
              )}
            </li>
          )
        }
        const { entry } = node
        return (
          <li className="file-row" key={entry.path} role="treeitem">
            <button
              className={`file-tree__file${selectedPath === entry.path ? ' file-tree__file--active' : ''}`}
              style={{ paddingLeft }}
              title={entry.path}
              disabled={entry.kind !== 'file'}
              onClick={() => onOpenFile(entry)}
            >
              {node.name}
            </button>
            {onPreview && entry.kind === 'file' && (
              <button className="quick-look" aria-label={`Quick preview ${entry.path}`}
                title="Quick preview" onClick={() => onPreview(entry)}>
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  strokeWidth="1.7" aria-hidden="true">
                  <path d="M2 12Q12 -3 22 12Q12 27 2 12Z" />
                  <circle cx="12" cy="12" r="3" />
                </svg>
              </button>
            )}
            {entry.kind !== 'file' && <span className="badge">{entry.kind}</span>}
          </li>
        )
      })}
    </ul>
  )
}

export function FilePanel(props: FilePanelProps) {
  const { requestedFile, revision } = props
  // A citation is a one-time request. Remounting the file list after a manual
  // collapse must not replay it. A fresh click creates a new request object.
  const [dismissed, setDismissed] = useState<FileRequest | null>()
  const request = revision.kind === 'pinned' && requestedFile?.commit === revision.commit
    && requestedFile !== dismissed ? requestedFile : null
  const [expanded, setExpanded] = useState(false)
  const open = expanded || !!request
  function toggle() {
    if (request) setDismissed(request)
    setExpanded(!open)
  }
  return <section className="file-panel">
    <h3><button className="files-toggle" aria-expanded={open} onClick={toggle}>
      <span aria-hidden="true">{open ? '▾' : '▸'}</span> Files
    </button></h3>
    {open && <FileContents {...props} requestedFile={request} />}
  </section>
}

/**
 * Committed file list + whitespace-preserving text preview for the selected
 * experiment at the selected revision. All asynchronous responses from
 * previous selections are ignored (AbortController), and the file selection
 * resets whenever the node or revision changes, so stale content can never
 * be shown under a new revision.
 */
function FileContents({ experimentId, revision, requestedFile, onRead, onEvidence }: FilePanelProps) {
  const commit = revision.kind === 'pinned' ? revision.commit : null
  const [listing, setListing] = useState<FileListing | null>(null)
  const [listingError, setListingError] = useState<ApiError | null>(null)
  const [preview, setPreview] = useState<TextFile | null>(null)
  const markdown = !!preview && isMarkdownPath(preview.path)
  const sourceRef = useEvidenceSource(onEvidence, experimentId, preview?.commit ?? '',
    preview?.path ?? '', preview?.content, markdown)
  const [imagePreview, setImagePreview] = useState<{ path: string; url: string } | null>(null)
  const [previewError, setPreviewError] = useState<ApiError | null>(null)
  const [expandedDirectories, setExpandedDirectories] = useState<Set<string>>(() => new Set())
  const previewHeading = useRef<HTMLHeadingElement>(null)
  const previewAbort = useRef<AbortController | null>(null)
  const tree = useMemo(() => buildFileTree(listing?.files ?? []), [listing])
  const directories = useMemo(() => directoryPaths(tree), [tree])

  useEffect(() => {
    const controller = new AbortController()
    setListing(null)
    setListingError(null)
    setPreview(null)
    setImagePreview(null)
    setPreviewError(null)
    setExpandedDirectories(new Set())
    api
      .files(experimentId, commit, controller.signal)
      .then(value => {
        if (controller.signal.aborted) return
        if (commit && value.commit !== commit) throw new Error('Unexpected file listing revision.')
        setListing(value)
      })
      .catch((error: unknown) => {
        if (!isAbortError(error)) setListingError(toApiError(error))
      })
    return () => controller.abort()
  }, [experimentId, commit])

  // A preview request that is still in flight when the panel unmounts (or a
  // new preview starts) is aborted so a stale response can never land.
  useEffect(() => () => previewAbort.current?.abort(), [])

  const openPath = (path: string, kind: FileKind = 'file') => {
    if (kind !== 'file') {
      setPreview(null)
      setImagePreview(null)
      setPreviewError({
        code: 'unsupported_content',
        message: `${path} is a ${kind}; only regular files can be previewed`,
      })
      return
    }
    previewAbort.current?.abort()
    setPreview(null)
    setImagePreview(null)
    setPreviewError(null)
    if (isImagePath(path)) {
      // the browser fetches the bytes from the same-origin raw endpoint
      setImagePreview({
        path,
        url: api.rawFileUrl(experimentId, path, commit),
      })
      return
    }
    const controller = new AbortController()
    previewAbort.current = controller
    api
      .file(experimentId, path, commit, controller.signal)
      .then(value => {
        if (controller.signal.aborted) return
        if (value.path !== path || (commit && value.commit !== commit)) {
          throw new Error('Unexpected file revision.')
        }
        setPreview(value)
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && !isAbortError(error)) setPreviewError(toApiError(error))
      })
  }

  const openFile = (entry: FileEntry) => {
    openPath(entry.path, entry.kind)
    requestAnimationFrame(() => previewHeading.current?.scrollIntoView?.({ block: 'start' }))
  }

  // Copilot source links open the exact committed file at the pinned revision
  // through the same validated text/image preview path as manual clicks.
  useEffect(() => {
    if (requestedFile && requestedFile.commit === commit) {
      openPath(requestedFile.path)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedFile, experimentId, commit])

  const toggleDirectory = (path: string) => {
    setExpandedDirectories((current) => {
      const next = new Set(current)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })
  }

  useEffect(() => {
    if (imagePreview && onEvidence) return () => onEvidence(null)
  }, [imagePreview, onEvidence])
  const selectImage = () => {
    if (imagePreview && listing && onEvidence) onEvidence({
      label: 'Image',
      excerpt: { id: experimentId, commit: listing.commit, path: imagePreview.path, type: 'image' },
    })
  }
  const selectedPath = preview?.path ?? imagePreview?.path ?? null

  return (
    <>
      {!listing && !listingError && <p role="status">Loading files…</p>}
      {listingError && (
        <p className="error">
          [{listingError.code}] {listingError.message}
        </p>
      )}
      {listing && (
        <p className="muted mono">
          {listing.files.length} files @ {listing.commit.slice(0, 12)}
        </p>
      )}
      <div className="file-tree-panel">
        {directories.length > 0 && (
          <div className="file-tree__actions">
            <button onClick={() => setExpandedDirectories(new Set(directories))}>Expand all</button>
            <button onClick={() => setExpandedDirectories(new Set())}>Collapse all</button>
          </div>
        )}
        <FileTreeList
          nodes={tree}
          expandedDirectories={expandedDirectories}
          onToggleDirectory={toggleDirectory}
          onOpenFile={entry => onRead && listing ? onRead(listing, entry.path) : openFile(entry)}
          onPreview={onRead ? openFile : undefined}
          selectedPath={selectedPath}
        />
      </div>

      <h3 ref={previewHeading}>Quick preview</h3>
      {selectedPath && listing && onRead && (
        <button onClick={() => onRead(listing, selectedPath)}>Open reader</button>
      )}
      {previewError && (
        <p className="error">
          [{previewError.code}] {previewError.message}
        </p>
      )}
      {!preview && !imagePreview && !previewError && (
        <p className="muted">Click a filename to read it or use the eye icon to preview it here.</p>
      )}
      {imagePreview && (
        <>
          <p className="muted mono">
            {imagePreview.path} @ {commit ? commit.slice(0, 12) : 'HEAD'}
          </p>
          <div className="image-preview">
            <img
              role="button" tabIndex={0} title="Select image for agent" onClick={selectImage}
              onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectImage() }
              }}
              src={imagePreview.url}
              alt={imagePreview.path}
              onError={() => {
                setImagePreview(null)
                setPreviewError({
                  code: 'preview_failed',
                  message: `could not load ${imagePreview.path} (unsupported format, missing, or too large)`,
                })
              }}
            />
          </div>
        </>
      )}
      {preview && (
        <>
          <p className="muted mono">
            {preview.path} @ {preview.commit.slice(0, 12)}
          </p>
          {markdown ? (
            <MarkdownView source={preview.content} sourceRef={sourceRef} />
          ) : (
            <pre ref={sourceRef} className="file-preview">{preview.content}</pre>
          )}
        </>
      )}
    </>
  )
}
