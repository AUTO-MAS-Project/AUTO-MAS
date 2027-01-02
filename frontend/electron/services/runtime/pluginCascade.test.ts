import { expect, it } from 'vite-plus/test'
import { linkedRemovals, nextRemoval, remainingCascade } from './pluginCascade'
import type { ConflictPlugin } from './pluginConflictReport'
function plugin(pluginName: string, dependents: string[] = []): ConflictPlugin {
  return {
    pluginName,
    dependents,
    packageName: pluginName + '-pkg',
    displayName: pluginName,
    installedVersion: '1',
    effectiveSpecifier: null,
    requiresDist: [],
    affectedData: { scripts: 0, plans: 0, games: 0 },
  }
}
it('共享下游去重、保留全部来源，环不会让主动项变成连带项', () => {
  const items = [plugin('a', ['b']), plugin('b', ['c']), plugin('c', ['a']), plugin('other', ['b'])]
  expect([...linkedRemovals(items, ['a', 'other'])]).toEqual([
    ['b', ['a', 'other']],
    ['c', ['a', 'other']],
  ])
})
it('联合求解无解时仅放宽有证据、已授权且无需保护的直接下游', () => {
  const items = [plugin('a', ['b']), plugin('b', ['c']), plugin('c')]
  const conflict = items.map(item => ({
    packageName: item.packageName,
    requirements: [],
    dependents: [],
  }))
  expect(nextRemoval(items, conflict, ['a'], ['c'], [])).toBeUndefined()
  expect(nextRemoval(items, conflict.slice(1), ['a'], ['b'], [])).toBeUndefined()
  expect(nextRemoval(items, conflict, ['a'], ['b'], ['b'])).toBeUndefined()
  expect(nextRemoval(items, conflict, ['a'], ['b', 'c'], [])).toBe('b')
  items[1].protected = true
  expect(nextRemoval(items, conflict, ['a'], ['b'], [])).toBeUndefined()
})

it('共享下游仅在最后一个来源撤销时失效，显式安装和受保护项除外', () => {
  const graph = [
    plugin('a', ['c', 'd']),
    plugin('b', ['c', 'd']),
    plugin('c'),
    { ...plugin('d'), protected: true },
  ]
  expect(remainingCascade(graph, ['b'], [], ['c', 'd'])).toEqual(['c'])
  expect(remainingCascade(graph, [], [], ['c'])).toEqual([])
  expect(remainingCascade(graph, ['a'], [{ pluginName: 'c' }], ['c'])).toEqual([])
})
