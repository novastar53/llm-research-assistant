import { useMemo, useState } from 'react'
import type { Grid } from './results'

type Sort = { column: number; direction: 'ascending' | 'descending' }
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
const numeric = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/

export function ResultTable({ grid, delimited }: { grid: Grid; delimited: boolean }) {
  const [filter, setFilter] = useState('')
  const [sort, setSort] = useState<Sort>()
  const [page, setPage] = useState(0)
  const [header, setHeader] = useState(true)
  const rows = useMemo(() => header ? grid.rows : [grid.columns, ...grid.rows], [grid, header])
  const columns = grid.columns.map((name, i) => header && name ? name : 'Column ' + (i + 1))
  const pageSize = Math.min(50, Math.floor(3000 / columns.length))
  const indices = useMemo(() => {
    const needle = filter.trim().toLocaleLowerCase()
    const ids = rows.map((_, i) => i).filter(i =>
      !needle || rows[i].some(cell => cell.toLocaleLowerCase().includes(needle)))
    if (!sort) return ids
    const { column, direction } = sort
    const numbers = rows.every(row => {
      const text = row[column].trim()
      return !text || (numeric.test(text) && Number.isFinite(Number(text)))
    })
    return ids.sort((i, j) => {
      const a = rows[i][column].trim()
      const b = rows[j][column].trim()
      if (!a || !b) return Number(!a) - Number(!b)
      const order = numbers ? Number(a) - Number(b) : collator.compare(a, b)
      return direction === 'ascending' ? order : -order
    })
  }, [rows, filter, sort])
  const pages = Math.ceil(indices.length / pageSize)
  const offset = page * pageSize
  function orderBy(column: number) {
    setPage(0)
    if (sort?.column !== column) setSort({ column, direction: 'ascending' })
    else if (sort.direction === 'ascending') setSort({ column, direction: 'descending' })
    else setSort(undefined)
  }

  return <div className="result-table">
    <div className="grid-tools">
      <input type="search" aria-label="Filter rows" value={filter} placeholder="Filter rows…"
        onChange={e => { setFilter(e.target.value); setPage(0) }} />
      <span role="status">{indices.length.toLocaleString()} of {rows.length.toLocaleString()} rows · {columns.length} columns</span>
      {delimited && <label><input type="checkbox" checked={header} onChange={e => {
        setHeader(e.target.checked)
        setSort(undefined)
        setPage(0)
      }} /> First row is header</label>}
    </div>
    <div className="grid-scroll" key={page}>
      <table aria-label="Result data">
        <thead><tr><th scope="col" title="Original row number">#</th>
          {columns.map((name, i) => {
            const direction = sort?.column === i ? sort.direction : undefined
            return <th key={i} scope="col" aria-sort={direction}>
              <button onClick={() => orderBy(i)} title={'Sort by ' + name}>{name}
                <span aria-hidden="true">{direction === 'ascending' ? '↑' : direction ? '↓' : '↕'}</span>
              </button>
            </th>
          })}
        </tr></thead>
        <tbody>{indices.slice(offset, offset + pageSize).map(i => <tr key={i}>
          <th scope="row">{i + 1}</th>
          {rows[i].map((value, j) => <td key={j} className={numeric.test(value) ? 'is-number' : undefined}>
            {value}
          </td>)}
        </tr>)}</tbody>
      </table>
      {!indices.length && <p>{rows.length ? 'No matching rows.' : 'No data rows.'}</p>}
    </div>
    {pages > 1 && <div className="grid-pagination">
      <button disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
      <span>Page {page + 1} of {pages}</span>
      <button disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>Next</button>
    </div>}
  </div>
}
