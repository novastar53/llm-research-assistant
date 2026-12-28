import { useLayoutEffect, useMemo, useState } from 'react'
import { pointerToken, useResultEvidence } from './resultEvidence'
import type { Grid } from './results'

type Sort = { column: number; direction: 'ascending' | 'descending' }
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
const numeric = /^([+-]?)(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:[eE]([+-]?\d+))?$/

// Compare the sign, decimal point position and significant digits separately.
// Converting the full value to Number loses large IDs and very small differences.
type Decimal = { sign: number; position: number; digits: string }

function decimal(text: string): Decimal | undefined {
  const match = numeric.exec(text)
  if (!match) return
  const fraction = match[3] ?? match[4] ?? ''
  const digits = ((match[2] ?? '') + fraction).replace(/^0+/, '')
  if (!digits) return { sign: 0, position: 0, digits: '' }
  const exponent = Number(match[5] ?? 0)
  const position = exponent + (digits.length - fraction.length)
  if (!Number.isSafeInteger(exponent) || !Number.isSafeInteger(position)) return
  let end = digits.length
  while (digits[end - 1] === '0') end--
  return { sign: match[1] === '-' ? -1 : 1, position, digits: digits.slice(0, end) }
}

function compareDecimal(a: Decimal, b: Decimal) {
  if (a.sign !== b.sign) return a.sign - b.sign
  const magnitude = a.position - b.position || (a.digits === b.digits ? 0 : a.digits < b.digits ? -1 : 1)
  return a.sign * magnitude
}

export function ResultTable({ grid, delimited, records }: {
  grid: Grid; delimited: boolean; records?: object[]
}) {
  const { selected, choose, clear } = useResultEvidence()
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
    const values = rows.map(row => row[column].trim())
    const decimals = values.map(decimal)
    const numbers = values.every((text, i) => !text || decimals[i] !== undefined)
    return ids.sort((i, j) => {
      const a = values[i]
      const b = values[j]
      if (!a || !b) return Number(!a) - Number(!b)
      const order = numbers ? compareDecimal(decimals[i]!, decimals[j]!) : collator.compare(a, b)
      return direction === 'ascending' ? order : -order
    })
  }, [rows, filter, sort])
  const pages = Math.ceil(indices.length / pageSize)
  const offset = page * pageSize
  const visible = indices.slice(offset, offset + pageSize)
  const selectedIndex = selected?.type === 'row' ? selected.record - (header ? 2 : 1)
    : selected?.type === 'json' ? Number(selected.pointer.split('/')[1]) : undefined
  useLayoutEffect(() => {
    if (selectedIndex !== undefined && !visible.includes(selectedIndex)) clear()
  }, [selectedIndex, visible, clear])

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
      <span>{delimited ? 'Click a row' : 'Click a value'} for agent context</span>
      <span role="status">{indices.length.toLocaleString()} of {rows.length.toLocaleString()} rows · {columns.length} columns</span>
      {delimited && <label><input type="checkbox" checked={header} onChange={e => {
        clear()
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
        <tbody>{visible.map(i => {
          // i indexes the unfiltered grid. Count the header in the original file.
          const record = i + (header ? 2 : 1)
          const active = delimited && selected?.type === 'row' && selected.record === record
          const pick = () => choose({ type: 'row', record, header }, 'Row ' + (i + 1))
          return <tr key={i} className={delimited ? 'select-row' : undefined} data-selected={active}
            onClick={delimited ? pick : undefined}>
            <th scope="row">{delimited
              ? <button aria-pressed={active} aria-label={'Select row ' + (i + 1) + ' for agent'}>{i + 1}</button>
              : i + 1}</th>
            {rows[i].map((value, j) => {
              const key = grid.columns[j]
              const pointer = records ? '/' + i + '/' + pointerToken(key) : ''
              return <td key={j} className={numeric.test(value) ? 'is-number' : undefined}>
                {records && Object.hasOwn(records[i], key)
                  ? <button className="json-cell" title="Select JSON value for agent"
                    aria-label={'Select ' + pointer + ' for agent'}
                    aria-pressed={selected?.type === 'json' && selected.pointer === pointer}
                    onClick={() => choose({ type: 'json', pointer }, pointer)}>{value || '""'}</button>
                  : value}
              </td>
            })}
          </tr>
        })}</tbody>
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
