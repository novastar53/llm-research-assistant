import DOMPurify from 'dompurify'
import katex from 'katex'
import MarkdownIt from 'markdown-it'
import texmath from 'markdown-it-texmath'
import 'katex/dist/katex.min.css'

// Repository-controlled markdown is untrusted input. Defense in depth:
// 1. markdown-it is configured with html: false, so raw HTML in the source
//    is escaped rather than passed through.
// 2. The rendered HTML is sanitized with DOMPurify. Source images and style
//    attributes/tags are forbidden entirely (no external resource loading,
//    per the spec), and only safe link protocols survive (DOMPurify blocks
//    javascript: etc.; markdown-it already validates schemes).
// 3. External links open in a new tab with noopener.
const md = new MarkdownIt({ html: false, linkify: true, breaks: false }).use(texmath, {
  engine: katex,
  delimiters: 'dollars',
  katexOptions: {
    // Repository Markdown is untrusted.  KaTeX's trust mode would permit
    // commands that emit arbitrary HTML, so leave it explicitly disabled.
    trust: false,
    throwOnError: false,
  },
})

// Never give the browser a source-provided image URL, even during parsing.
// Only the reader supplies a resolver for regular raster files at a fixed commit.
type ImageResolver = (relativePath: string) => string | undefined
md.renderer.rules.image = (tokens, index, _options, env) => {
  const token = tokens[index]
  const resolve = env?.resolveImage as ImageResolver | undefined
  const src = resolve?.(String(token.attrGet('src') ?? ''))
  if (!src) return resolve ? md.utils.escapeHtml(token.content) : ''
  return `<img role="button" tabindex="0" title="Select figure for agent" loading="lazy" src="${md.utils.escapeHtml(src)}" alt="${md.utils.escapeHtml(token.content)}">`
}

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'A') {
    node.setAttribute('target', '_blank')
    node.setAttribute('rel', 'noopener noreferrer')
  }
})

/** Render untrusted markdown source to sanitized HTML safe for inline display. */
export function renderMarkdown(source: string, resolveImage?: ImageResolver, mapLines = false): string {
  const env = { resolveImage }
  const tokens = md.parse(source, env)
  if (mapLines) {
    for (const token of tokens) {
      if (token.map && (token.nesting === 1 || token.type === 'fence' || token.type === 'code_block')) {
        token.attrSet('data-source-lines', token.map.join(':'))
      }
    }
  }
  return DOMPurify.sanitize(md.renderer.render(tokens, md.options, env), {
    FORBID_TAGS: resolveImage ? ['style'] : ['img', 'style'],
    FORBID_ATTR: ['style'],
  })
}

/** Whether a committed path is treated as markdown in the preview panel. */
export function isMarkdownPath(path: string): boolean {
  return /\.(md|markdown)$/i.test(path)
}
