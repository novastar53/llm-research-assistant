import type { RepositoryRun } from './types'

export interface RunIndicator {
  running: number
  failed: number
  label: string
}

export function runIndicators(runs: RepositoryRun[], checked: number, stale: boolean) {
  const counts = new Map<string, RunIndicator>()
  const overdueIds = new Set<string>()
  for (const { experiment_id, state, stale: overdue } of runs) {
    if (state !== 'running' && state !== 'failed') continue
    const row = counts.get(experiment_id) ?? { running: 0, failed: 0, label: '' }
    if (overdue) overdueIds.add(experiment_id)
    row[state]++
    counts.set(experiment_id, row)
  }
  for (const [id, row] of counts) {
    row.label = (stale || overdueIds.has(id) ? 'Stale · ' : '') + 'rex snapshot · ' + new Date(checked).toLocaleString()
      + ' · ' + row.running + ' running · ' + row.failed + ' failed across all commits'
  }
  return counts
}
