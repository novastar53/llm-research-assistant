import { useEffect, useMemo, useState } from 'react'

import { api, toApiError } from './api'
import { matchesFor, matchesMetadata, statuses, type Filters } from './Filters'
import type { Graph, SearchResults } from './types'

export const SEARCH_DELAY = 300

interface Query {
  phrase: string
  fileQuery?: string
  status?: string
  tag?: string
  filesOnly?: boolean
  error?: string
}

export function parseSearch(input: string): Query {
  const invalid = (error: string) => ({ phrase: '', error })
  if ((input.match(/"/g)?.length ?? 0) % 2) return invalid('Close the double quote to search.')
  const filters = new Map<string, string>()
  const words: string[] = []
  const fileTokens: string[] = []
  // Preserve the original quoting for the existing Git file-query parser.
  for (const token of input.match(/(?:[^\s"]+|"[^"]*")+/g) ?? []) {
    const value = token.replaceAll('"', '')
    const filter = /^(type|tag|status|file):(.*)$/.exec(value)
    if (!filter) words.push(value)
    else {
      const [, key, arg] = filter
      if (!arg || filters.has(key)) return invalid('Provide one value for ' + key + ':')
      filters.set(key, arg)
      if (key === 'type' || key === 'tag') continue
    }
    fileTokens.push(token)
  }
  const type = filters.get('type')
  const status = filters.get('status')
  if (type && type !== 'experiment' && type !== 'file') {
    return invalid('Use type:experiment or type:file.')
  }
  if (status && !Object.hasOwn(statuses, status)) return invalid('Unknown experiment status.')
  if (type === 'experiment' && filters.has('file')) {
    return invalid('Remove file: to search experiment metadata.')
  }
  const phrase = words.join(' ').trim()
  const filesOnly = type === 'file' || filters.has('file')
  if (filesOnly && !phrase) return invalid('Enter text to find in files.')
  return {
    phrase, filesOnly, tag: filters.get('tag'), status,
    fileQuery: phrase && type !== 'experiment' ? fileTokens.join(' ') : undefined,
  }
}

function planSearch(graph: Graph | null, filters: Filters, input: string) {
  const query = parseSearch(input)
  const active = !!input.trim() || Object.values(filters).some(Boolean)
  const eligible = graph && active && !query.error ? matchesFor(graph, filters, '', query) : new Set<string>()
  const term = query.phrase.toLocaleLowerCase()
  const experiments = graph && eligible.size && !query.filesOnly
    ? graph.nodes.filter(node => eligible.has(node.manifest.id) && (!term || matchesMetadata(node, term)))
    : []
  return { ...query, active, eligible, experiments }
}

type Plan = ReturnType<typeof planSearch>
interface FileResponse {
  plan: Plan
  data?: SearchResults
  error?: string
}

export function useExplorerSearch(graph: Graph | null, filters: Filters, input: string) {
  const plan = useMemo(() => planSearch(graph, filters, input), [graph, filters, input])
  const [response, setResponse] = useState<FileResponse>()
  const [retry, setRetry] = useState(0)
  const current = response?.plan === plan ? response : undefined
  const { fileQuery, eligible, experiments } = plan

  useEffect(() => {
    if (!fileQuery || !eligible.size) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    const request = (attempt: number) => {
      api.searchFiles(fileQuery, [...eligible], signal).then(data => {
        if (!signal.aborted) setResponse({ plan, data })
      }).catch(err => {
        if (signal.aborted) return
        const error = toApiError(err)
        // An aborted HTTP request may still be finishing its Git scan.
        if (error.code === 'busy' && attempt < 4) {
          timer = window.setTimeout(() => request(attempt + 1), SEARCH_DELAY * 2 ** attempt)
        } else setResponse({ plan, error: error.message })
      })
    }
    timer = window.setTimeout(() => request(0), SEARCH_DELAY)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [plan, fileQuery, eligible, retry])

  const data = current?.data
  const matches = useMemo(() => {
    const ids = new Set(experiments.map(node => node.manifest.id))
    for (const id of data?.experiments ?? []) if (eligible.has(id)) ids.add(id)
    return ids
  }, [experiments, data, eligible])
  return {
    ...plan, matches, data, fileError: current?.error,
    pending: Boolean(fileQuery && eligible.size && !current),
    retry: () => { setResponse(undefined); setRetry(n => n + 1) },
  }
}
