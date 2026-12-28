import { useEffect, useState } from 'react'
import { api } from './api'
import { useRunPage } from './Runs'
import type { RepositoryRun, RunCosts, RunProgress } from './types'

const usd = (amount: string | null) => amount === null ? 'Unknown' :
  Number(amount).toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 6 })

function Breakdown({ data }: { data: RunCosts }) {
  const [group, setGroup] = useState('Experiment')
  const items = group === 'Run' ? data.runs.map(row => ({
    ...row, title: [row.run_id, row.experiment_id, row.project].join(' · '),
    detail: row.synced_at ? new Date(row.synced_at).toLocaleString() : 'Never',
  })) : (group === 'Experiment' ? data.experiments : data.projects).map(row => ({
    ...row, title: 'project' in row ? row.project : row.experiment_id,
    detail: row.billed_count + ' / ' + row.rentals,
  }))
  const { visible, controls } = useRunPage<(typeof items)[number]>(items, group)
  const total = data.totals
  return <>
    <div className="run-dashboard__totals">
      <strong>Runpod · {total.rentals} rentals</strong>
      <span>Estimated {usd(total.estimated_usd)}</span>
      <span>Billed {usd(total.billed_usd)} ({total.billed_count}/{total.rentals} reported)</span>
    </div>
    <p className="muted">Last known charges for this repository, including released Pods.
      {' '}Sync billing in a terminal with <code>scientist runpod costs --sync</code>, then reload.
      {data.skipped > 0 && <> Skipped {data.skipped} local records.</>}</p>
    {total.rentals > 0 && <>
      <label>Group by <select value={group} onChange={e => setGroup(e.target.value)}>
        <option>Experiment</option><option>Project</option><option>Run</option>
      </select></label>
      <div className="run-dashboard__table">
        <table aria-label="Runpod costs">
          <thead><tr><th>{group}</th><th>Estimated</th><th>Billed</th>
            <th>{group === 'Run' ? 'Last sync' : 'Reported rentals'}</th></tr></thead>
          <tbody>{visible.map(row => <tr key={row.title}>
            <td>{row.title}</td><td>{usd(row.estimated_usd)}</td>
            <td>{usd(row.billed_usd)}</td><td>{row.detail}</td>
          </tr>)}</tbody>
        </table>
      </div>
      {controls}
    </>}
  </>
}

export function Costs() {
  const [data, setData] = useState<RunCosts>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const request = new AbortController()
    api.costs(request.signal).then(value => {
      if (!request.signal.aborted) setData(value)
    }).catch(() => { if (!request.signal.aborted) setFailed(true) })
    return () => request.abort()
  }, [])
  if (failed) return <p role="alert">Could not read local billing records. Check the Git origin and retry.</p>
  return data ? <Breakdown data={data} /> : <p>Reading local billing records…</p>
}

const format = (n: number) => n.toLocaleString(undefined, { maximumSignificantDigits: 5 })

function Curve({ samples }: Pick<RunProgress, 'samples'>) {
  const [choice, setChoice] = useState('')
  const names = [...new Set(samples.flatMap(row => Object.keys(row)))].filter(name => name !== 'step')
  if (!names.length) return <p className="muted">No metrics yet. Append a step and numeric values to
    {' '}<code>$REX_ARTIFACTS/metrics.jsonl</code> during training.</p>
  const metric = names.includes(choice) ? choice : names[0]
  const points = samples.filter(row => Number.isFinite(row[metric])).sort((a, b) => a.step - b.step)
  const last = points[points.length - 1]
  const first = points[0]
  const high = Math.max(...points.map(row => row[metric]))
  const low = Math.min(...points.map(row => row[metric]))
  const x = (step: number) => 86 + (step - first.step) / (last.step - first.step || 1) * 478
  const y = (n: number) => high === low ? 65 : 116 - (n - low) / (high - low) * 100
  return <div>
    <label>Metric <select value={metric} onChange={e => setChoice(e.target.value)}>
      {names.map(name => <option key={name}>{name}</option>)}
    </select></label>
    {' '}<strong>{format(last[metric])}</strong> · Step {format(last.step)}
    <svg viewBox="0 0 610 148" role="img" aria-label={metric + ' by step, ' + points.length + ' samples'}>
      <path d="M86 16H564 M86 66H564 M86 116H564" stroke="var(--border)" />
      <g fill="var(--muted)" fontSize="12">
        <text x="78" y={y(high) + 4} textAnchor="end">{format(high)}</text>
        {high !== low && <text x="78" y="120" textAnchor="end">{format(low)}</text>}
        <text x="86" y="138">{format(first.step)}</text>
        {last.step !== first.step && <text x="564" y="138" textAnchor="end">{format(last.step)}</text>}
      </g>
      <polyline fill="none" stroke="var(--accent)" strokeWidth="2.5" strokeLinejoin="round"
        points={points.map(row => [x(row.step), y(row[metric])].join(',')).join(' ')} />
      <circle cx={x(last.step)} cy={y(last[metric])} r="4" fill="var(--accent)" />
    </svg>
  </div>
}

export function Progress({ run }: { run: RepositoryRun }) {
  const [data, setData] = useState<RunProgress>()
  const [failed, setFailed] = useState(false)
  const [checked, setChecked] = useState(0)
  const { run_id: id, experiment_id: experiment, source_commit: commit } = run
  useEffect(() => {
    if (!id) return
    let controller: AbortController | undefined
    let timer: number | undefined
    let finished = false
    let failures = 0
    async function poll() {
      if (document.hidden || finished || !id) return
      const request = controller = new AbortController()
      try {
        const result = await api.progress(id, request.signal)
        if (request.signal.aborted) return
        if (result.run_id !== id || result.source_commit !== commit || result.experiment_id !== experiment) {
          throw new Error('Run changed')
        }
        setData(result)
        failures = 0
        setChecked(Date.now())
        setFailed(false)
        finished = !result.running
      } catch {
        failures++
        if (!request.signal.aborted) setFailed(true)
      }
      if (!finished && !request.signal.aborted) timer = window.setTimeout(poll, 5000 * 2 ** Math.min(4, failures))
    }
    function stop() {
      controller?.abort()
      window.clearTimeout(timer)
    }
    function visibility() { stop(); void poll() }
    document.addEventListener('visibilitychange', visibility)
    void poll()
    return () => { stop(); document.removeEventListener('visibilitychange', visibility) }
  }, [id, experiment, commit])
  return <section className="run-progress" aria-label={'Progress for ' + id}>
    <div>
      <strong>{id}</strong>
      {failed ? <p role="alert">{data && 'Stale sample. '}Check rex 0.2.0 and worker access.</p>
        : <p className="muted">{!data ? 'Sampling…' : data.running ? 'Checks every 5s' : 'Final sample'}</p>}
      {!!checked && <p className="muted">As of {new Date(checked).toLocaleTimeString()}</p>}
      {data?.gpus.map(gpu => <div key={gpu.index}>
        GPU {gpu.index} · {gpu.utilization}% · {gpu.used_mib} / {gpu.total_mib} MiB
        <progress max="100" aria-label={'GPU ' + gpu.index + ' utilization'} value={gpu.utilization} />
      </div>)}
      {data?.running && !data.gpus.length && <p className="muted">No GPU sample</p>}
    </div>
    {data && <Curve samples={data.samples} />}
  </section>
}
