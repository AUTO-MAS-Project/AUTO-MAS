import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope, ref } from 'vue'
import {
  useQueueScopedList,
} from './useQueueScopedList'

type Row = { id: string; v: string }
const rows = (...vs: string[]): Row[] => vs.map((v, i) => ({ id: `r${i}`, v }))

function setup() {
  const active = ref('')
  const scope = effectScope()
  const list = scope.run(() => useQueueScopedList<Row>(active))!
  // 与页面的 selectQueue 一致：先改 activeQueueId，再通知列表
  const select = (queueId: string) => {
    active.value = queueId
    list.select(queueId)
  }
  return { list, select, scope }
}

/** 先读回 A 与 B，停在 A 上 */
function withAandB() {
  const ctx = setup()
  ctx.select('A')
  ctx.list.commit('A', rows('a1'))
  ctx.select('B')
  ctx.list.commit('B', rows('b1'))
  ctx.select('A')
  ctx.list.commit('A', rows('a1'))
  return ctx
}

describe('useQueueScopedList', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('切到没有缓存的队列：保留上一个队列的内容并锁住，写入目标仍是上一个队列', () => {
    const { list, select } = setup()
    select('A')
    list.commit('A', rows('a1'))
    select('B')
    expect(list.items.value).toEqual(rows('a1'))
    expect(list.ownerQueueId.value).toBe('A')
    expect(list.locked.value).toBe(true)

    list.commit('B', rows('b1'))
    expect(list.items.value).toEqual(rows('b1'))
    expect(list.ownerQueueId.value).toBe('B')
    expect(list.locked.value).toBe(false)
  })

  it('迟到的旧队列结果只进它自己的缓存，不替换当前显示也不解锁', () => {
    const { list, select } = withAandB()
    select('B')
    list.commit('A', rows('a-late'))
    expect(list.items.value).toEqual(rows('b1'))
    expect(list.ownerQueueId.value).toBe('B')
    expect(list.locked.value).toBe(true)

    list.commit('B', rows('b1'))
    select('A')
    expect(list.items.value).toEqual(rows('a-late'))
  })

  it('读失败：还显示着别的队列内容时清空，按新队列显示空表并解锁', () => {
    const { list, select } = setup()
    select('A')
    list.commit('A', rows('a1'))
    select('B')
    list.fail('B')
    expect(list.items.value).toEqual([])
    expect(list.ownerQueueId.value).toBe('B')
    expect(list.locked.value).toBe(false)
  })

  it('别的队列读失败不影响当前显示和锁定', () => {
    const { list, select } = withAandB()
    select('B')
    list.fail('A')
    expect(list.items.value).toEqual(rows('b1'))
    expect(list.locked.value).toBe(true)
  })

  it('就地保存结果属于已切走的队列：只改它的缓存，不动当前显示', () => {
    const { list, select } = withAandB()
    select('B')
    list.commit('B', rows('b1'))
    list.patch('A', 'r0', item => (item.v = 'a1-saved'))
    expect(list.items.value).toEqual(rows('b1'))
    select('A')
    expect(list.items.value).toEqual(rows('a1-saved'))
  })

})
