import { expect, it } from 'vite-plus/test'
import { reuse } from './reuse'

it('内容一样交回原来那一份，差一点就用新的', () => {
  const old = { id: 'a', list: [1, { x: null }] }
  expect(reuse({ id: 'a', list: [1, { x: null }] }, old)).toBe(old)
  for (const next of [
    { id: 'a', list: [1, { x: undefined }] },
    { id: 'a', list: [1, { x: null }, 2] },
    { id: 'a', list: { 0: 1, 1: { x: null } } },
  ]) {
    expect(reuse<unknown>(next, old)).toBe(next)
  }
  expect(reuse([1], undefined)).toEqual([1])
})
