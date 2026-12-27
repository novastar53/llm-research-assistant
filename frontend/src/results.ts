/** Local, bounded previews of committed result files. The original source stays intact. */
export function resultFormat(path: string) {
  return /\.(csv|tsv|json|ipynb)$/i.exec(path)?.[1].toLowerCase()
}

export type Grid = { columns: string[]; rows: string[][] }
const MAX_COLUMNS = 256
const MAX_CELLS = 500_000

// Quotes, escaped quotes and newlines are part of the data. Do not coerce
// fields to numbers, dates or formulas when parsing a research dataset.
export function parseDelimited(source: string, delimiter: string): Grid {
  const rows: string[][] = []
  let row: string[] = []
  let field = ''
  let quoted = false
  let closed = false
  let cells = 0
  function finishField() {
    if (++cells > MAX_CELLS || row.length >= MAX_COLUMNS) {
      throw new Error('Table exceeds 500,000 fields or 256 columns.')
    }
    row.push(field)
    field = ''
    closed = false
  }
  function finishRow() {
    if (rows.length && row.length !== rows[0].length) {
      throw new Error('Inconsistent column count in record ' + (rows.length + 1) + '.')
    }
    if (rows.length > 100_000) throw new Error('Table exceeds 100,000 rows.')
    rows.push(row)
    row = []
  }
  for (let i = 0; i < source.length; i++) {
    const char = source[i]
    if (quoted) {
      if (char !== '"') field += char
      else if (source[i + 1] === '"') { field += '"'; i++ }
      else { quoted = false; closed = true }
    } else if (char === delimiter) finishField()
    else if (char === '\n' || char === '\r') {
      if (char === '\r' && source[i + 1] === '\n') i++
      if (row.length || field || closed) { finishField(); finishRow() }
    } else if (closed) throw new Error('Unexpected text after a closing quote.')
    else if (char === '"') {
      if (field) throw new Error('Unexpected quote in an unquoted field.')
      quoted = true
    } else field += char
  }
  if (quoted) throw new Error('Unclosed quoted field.')
  if (row.length || field || closed) { finishField(); finishRow() }
  if (!rows.length) throw new Error('No records found.')
  return { columns: rows[0], rows: rows.slice(1) }
}

export function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value) && !(value instanceof NumericLiteral)
}

// The tree and table display numeric tokens exactly as the experiment wrote them.
export class NumericLiteral {
  constructor(readonly text: string) {}
}

function parseJson(source: string, notebook: boolean): unknown {
  // Bound nesting and object count before allocating a large object graph.
  const numbers: NumericLiteral[] = []
  const parts: string[] = []
  let start = 0
  let depth = 0
  let items = 0
  let string = false
  for (let i = 0; i < source.length; i++) {
    const char = source[i]
    if (char === '"') string = !string
    else if (string) {
      if (char === '\\') i++
    } else if (!notebook && (char === '-' || (char >= '0' && char <= '9'))) {
      // Replace numeric tokens with indexes, independent of object key order
      // and JSON.parse reviver source support. Skip quoted strings entirely.
      let end = i + 1
      while (end < source.length && /[0-9eE+.-]/.test(source[end])) end++
      parts.push(source.slice(start, i), String(numbers.length))
      numbers.push(new NumericLiteral(source.slice(i, end)))
      start = end
      i = end - 1
    } else if (char === '[' || char === '{') {
      if (++depth > 100) throw new Error('JSON exceeds 100 levels of nesting.')
      items++
    } else if (char === ']' || char === '}') depth--
    else if (char === ',') items++
    if (items > 200_000 || numbers.length > 200_000) throw new Error('Too many entries to render.')
  }
  // Validate the original before substituting anything, including malformed numbers.
  const parsed = JSON.parse(source)
  if (!numbers.length) return parsed
  parts.push(source.slice(start))
  return JSON.parse(parts.join(''), (_key, value) =>
    typeof value === 'number' ? numbers[value] : value)
}

function asTable(value: unknown): Grid | undefined {
  if (!Array.isArray(value) || !value.length) return
  const keys = new Set<string>()
  for (const row of value) {
    if (!record(row)) return
    for (const [key, item] of Object.entries(row)) {
      if (record(item) || Array.isArray(item)) return
      keys.add(key)
      if (keys.size > MAX_COLUMNS || keys.size * value.length > MAX_CELLS) return
    }
  }
  if (!keys.size) return
  const columns = [...keys]
  const rows = value.map(row => columns.map(key => {
    if (!Object.hasOwn(row, key)) return ''
    const item = row[key]
    return item instanceof NumericLiteral ? item.text : String(item)
  }))
  return { columns, rows }
}

type Result =
  | { kind: 'table'; grid: Grid }
  | { kind: 'json'; value: unknown; grid?: Grid }
  | { kind: 'notebook'; cells: Record<string, unknown>[] }
  | { kind: 'error'; message: string }

export function parseResult(source: string, format: string): Result {
  const text = source.replace(/^\uFEFF/, '')
  try {
    if (format === 'csv' || format === 'tsv') {
      return { kind: 'table', grid: parseDelimited(text, format === 'csv' ? ',' : '\t') }
    }
    const value = parseJson(text, format === 'ipynb')
    if (format === 'json') return { kind: 'json', value, grid: asTable(value) }
    if (!record(value) || value.nbformat !== 4 || !Array.isArray(value.cells) ||
        !value.cells.every(record)) throw new Error('Expected a Jupyter v4 notebook.')
    return { kind: 'notebook', cells: value.cells }
  } catch (err) {
    return { kind: 'error', message: err instanceof SyntaxError ? 'Invalid JSON.' :
      err instanceof Error ? err.message : 'Unable to render this file.' }
  }
}
