/** Whether a committed path is treated as markdown in the preview panel. */
export function isMarkdownPath(path: string): boolean {
  return /\.(md|markdown)$/i.test(path)
}

export function resultFormat(path: string) {
  return /\.(csv|tsv|json|ipynb)$/i.exec(path)?.[1].toLowerCase()
}
