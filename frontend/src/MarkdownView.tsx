import { useMemo, type RefCallback } from 'react'
import { renderMarkdown } from './markdown'
import { useInlineFigures } from './resultEvidence'

export function MarkdownView({ source, sourceRef, resolve, chat }: {
  source: string
  sourceRef?: RefCallback<HTMLElement>
  resolve?: (path: string) => string | undefined
  chat?: boolean
}) {
  const figures = useInlineFigures()
  const html = useMemo(() => ({ __html: renderMarkdown(source, resolve, !!sourceRef) }),
    [source, resolve, sourceRef])
  if (resolve) return <article ref={sourceRef} {...figures} className="markdown-preview reader-prose"
    dangerouslySetInnerHTML={html} />
  return <div ref={sourceRef} className={chat ? 'markdown-preview chat-message__body' : 'markdown-preview'}
    dangerouslySetInnerHTML={html} />
}
