// @vitest-environment jsdom
import { expect, it } from 'vitest'
import { experimentLink, parseRoute, resolvePin, scoped } from './workspace'

it('scopes requests without changing existing parameters', () => {
  expect(scoped('/api/graph', 'left')).toBe('/api/graph?repo=left')
  expect(scoped('/api/heads', 'right')).toBe('/api/heads?repo=right')
  expect(scoped('/api/file?path=x%26y', 'left')).toBe('/api/file?path=x%26y&repo=left')
  expect(scoped('/api/graph', '')).toBe('/api/graph')
})

it('handles repository roots, experiment links and the single-repo route', () => {
  const url = (path: string) => new URL(path, 'http://localhost')
  expect(parseRoute(url('/repos/alpha')).alias).toBe('alpha')
  expect(parseRoute(url('/repos/beta/experiments/test?commit=abcdef0'))).toEqual({
    alias: 'beta', experiment: 'test', commit: 'abcdef0',
  })
  expect(parseRoute(url(experimentLink('test', 'a'.repeat(40)))).commit).toBe('a'.repeat(40))
})

it('resolves only unambiguous experiment revisions', () => {
  const commits = ['abcdef01', 'abcdef02'].map(prefix => ({
    commit: prefix.padEnd(40, '0'), committed_at: '', subject: '',
  }))
  expect(resolvePin('ABCDEF01', commits)).toBe(commits[0].commit)
  for (const invalid of ['', 'ab', 'abcdef0', '1234567', 'HEAD']) {
    expect(() => resolvePin(invalid, commits)).toThrow()
  }
})
