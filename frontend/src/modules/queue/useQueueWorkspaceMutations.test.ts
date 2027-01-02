import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import type { QueueWorkspaceRecord } from './useQueueWorkspace'
import { useQueueWorkspaceMutations } from './useQueueWorkspaceMutations'

const mocks = vi.hoisted(() => {
  vi.stubGlobal('window', {
    electronAPI: { getLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn() }) },
  })
  return {
    reorderItems: vi.fn(),
    deleteItem: vi.fn(),
    updateItem: vi.fn(),
    updateSchedule: vi.fn(),
    updateTimeSet: vi.fn(),
    getTimeSet: vi.fn(),
    deleteTimeSet: vi.fn(),
    messageError: vi.fn(),
  }
})

vi.mock('vue-i18n', async importOriginal => {
  const actual = await importOriginal<typeof import('vue-i18n')>()
  return { ...actual, useI18n: () => ({ t: (k: string) => k }) }
})
vi.mock('ant-design-vue', () => ({
  message: { error: mocks.messageError, success: vi.fn(), info: vi.fn() },
}))
vi.mock('@/core/tasks/useQueueApi', () => ({
  queueApi: {
    reorderItems: mocks.reorderItems,
    deleteItem: mocks.deleteItem,
    updateItem: mocks.updateItem,
    updateSchedule: mocks.updateSchedule,
  },
}))
vi.mock('@/core/config/useTimeSetApi', () => ({
  Service: {
    updateTimeSetApiQueueTimeUpdatePost: mocks.updateTimeSet,
    deleteTimeSetApiQueueTimeDeletePost: mocks.deleteTimeSet,
  },
}))
vi.mock('@/api', () => ({ Service: { getTimeSetApiQueueTimeGetPost: mocks.getTimeSet } }))

const deferred = <T>() => {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const makeQueue = (): QueueWorkspaceRecord => ({
  id: 'q1',
  name: 'Queue 1',
  info: {},
  cycle: {},
  hints: [],
  listsLoaded: true,
  items: [
    { id: 'a', script: 's1', userIds: null, session: 'inherit', schedule: { Days: ['Sunday'] } },
    { id: 'b', script: 's2', userIds: null, session: 'inherit', schedule: { Days: ['Sunday'] } },
    { id: 'c', script: 's3', userIds: null, session: 'inherit', schedule: { Days: ['Sunday'] } },
  ],
  times: [
    { id: 't1', time: '08:00', enabled: false, days: ['Sunday'] },
    { id: 't2', time: '09:00', enabled: false, days: ['Sunday'] },
    { id: 't3', time: '10:00', enabled: false, days: ['Sunday'] },
  ],
})

const createMutations = (q: QueueWorkspaceRecord) => {
  const loadQueueLists = vi.fn().mockResolvedValue(undefined)
  const refreshQueueConfig = vi.fn().mockResolvedValue(undefined)
  const mutations = useQueueWorkspaceMutations({
    queues: { value: [q] },
    getScriptName: id => id ?? '',
    loadQueueLists,
    refreshQueueConfig,
    recordChange: vi.fn(),
    persistQueueOrder: vi.fn(),
    onQueueCreated: vi.fn(),
    onQueueDeleted: vi.fn(),
    onItemAdded: vi.fn(),
    onItemRemoved: vi.fn(),
  })
  return { mutations, loadQueueLists, refreshQueueConfig }
}

describe('useQueueWorkspaceMutations consistency', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getTimeSet.mockReset().mockResolvedValue({ code: 200, data: {} })
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn() }) },
    })
  })

  it('拖拽步骤排序失败时无需额外回读即可恢复拖前顺序，连续拖拽先败后成停在确认顺序', async () => {
    const q = makeQueue()
    const { mutations, loadQueueLists } = createMutations(q)

    // 模拟 vuedraggable 已将 A(0) 移到 1：[B, A, C]
    q.items.splice(1, 0, ...q.items.splice(0, 1))
    mocks.reorderItems.mockResolvedValueOnce({ code: 500, message: 'fail' })
    const ok1 = await mutations.reorderItems(q, 0, 1, false)
    expect(ok1).toBe(false)
    expect(q.items.map(i => i.id)).toEqual(['a', 'b', 'c'])
    expect(loadQueueLists).not.toHaveBeenCalled()

    // 连续拖拽：第一次失败，第二次成功，最终应停在服务端确认的顺序 [b, c, a]
    const d1 = deferred<{ code: number; message?: string }>()
    const d2 = deferred<{ code: number; message?: string }>()
    mocks.reorderItems.mockReturnValueOnce(d1.promise).mockReturnValueOnce(d2.promise)

    q.items.splice(1, 0, ...q.items.splice(0, 1)) // [b, a, c]
    const p1 = mutations.reorderItems(q, 0, 1, false)
    q.items.splice(1, 0, ...q.items.splice(2, 1)) // [b, c, a]
    const p2 = mutations.reorderItems(q, 2, 1, false)

    d1.resolve({ code: 500, message: 'fail' })
    await p1
    d2.resolve({ code: 200 })
    await p2

    expect(q.items.map(i => i.id)).toEqual(['b', 'c', 'a'])
    expect(loadQueueLists).not.toHaveBeenCalled()
  })

  it('连续删除任务与定时项乱序回包时按 ID 精准移除，不误删第三项', async () => {
    const q = makeQueue()
    const { mutations } = createMutations(q)

    const itemA = deferred<{ code: number }>()
    const itemB = deferred<{ code: number }>()
    mocks.deleteItem.mockReturnValueOnce(itemA.promise).mockReturnValueOnce(itemB.promise)
    const pa = mutations.deleteItem(q, 'a')
    const pb = mutations.deleteItem(q, 'b')
    itemA.resolve({ code: 200 })
    await pa
    itemB.resolve({ code: 200 })
    await pb
    expect(q.items.map(i => i.id)).toEqual(['c'])

    const time1 = deferred<{ code: number }>()
    const time2 = deferred<{ code: number }>()
    mocks.updateTimeSet.mockReset()
    mocks.deleteTimeSet.mockReturnValueOnce(time1.promise).mockReturnValueOnce(time2.promise)
    const pt1 = mutations.deleteTimeSet(q, 't1')
    const pt2 = mutations.deleteTimeSet(q, 't2')
    time1.resolve({ code: 200 })
    await pt1
    time2.resolve({ code: 200 })
    await pt2
    expect(q.times.map(t => t.id)).toEqual(['t3'])
  })

  it('日历配置写入失败后可重试，成功回读预告且回读失败不重发写入', async () => {
    const q = makeQueue()
    const ts = q.times[0]
    Object.assign(ts, { scheduleType: 'weekly', startDate: '2027-01-01', intervalDays: 2 })
    const { mutations } = createMutations(q)
    const patch = {
      scheduleType: 'calendar_interval' as const,
      startDate: '2027-02-01',
      intervalDays: 3,
    }
    mocks.updateTimeSet.mockResolvedValueOnce({ code: 500 }).mockResolvedValue({ code: 200 })
    expect(await mutations.updateTimeSet(q, ts, patch, '', '', '')).toBe(false)
    expect(ts).toMatchObject({ scheduleType: 'weekly', startDate: '2027-01-01', intervalDays: 2 })
    mocks.getTimeSet.mockResolvedValueOnce({
      code: 200,
      data: { t1: { Info: { next_run_at: '2027-02-01T08:00:00+08:00' } } },
    })
    expect(await mutations.updateTimeSet(q, ts, patch, '', '', '')).toBe(true)
    expect(ts).toMatchObject({ ...patch, nextRunAt: '2027-02-01T08:00:00+08:00' })
    expect(mocks.updateTimeSet.mock.lastCall?.[0].data.Info).toEqual({
      schedule_type: 'calendar_interval',
      start_date: '2027-02-01',
      interval_days: 3,
    })
    mocks.getTimeSet.mockRejectedValueOnce(new Error('offline'))
    expect(await mutations.updateTimeSet(q, ts, { intervalDays: 4 }, '', '', '')).toBe(true)
    expect(ts.intervalDays).toBe(4)
    expect(ts.nextRunAt).toBeNull()
    expect(mocks.updateTimeSet).toHaveBeenCalledTimes(3)
  })

  it('后续编辑使旧回读失效，旧预告不会覆盖等待保存的新规则', async () => {
    const q = makeQueue()
    const ts = q.times[0]
    const { mutations } = createMutations(q)
    mocks.updateTimeSet.mockResolvedValue({ code: 200 })
    const read = deferred<{ code: number; data: object }>()
    mocks.getTimeSet.mockReturnValueOnce(read.promise)
    const first = mutations.updateTimeSet(q, ts, { intervalDays: 2 }, '', '', '')
    await vi.waitFor(() => expect(mocks.getTimeSet).toHaveBeenCalledTimes(1))
    const second = mutations.updateTimeSet(q, ts, { intervalDays: 3 }, '', '', '')
    read.resolve({
      code: 200,
      data: { t1: { Info: { next_run_at: '2027-01-01T08:00:00+08:00' } } },
    })
    await first
    expect(ts.nextRunAt).toBeNull()
    await second
    expect(ts.intervalDays).toBe(3)
  })

  it('日历只写本地钟点且不重启被其他窗口停用的规则，失败仅回滚本地钟点', async () => {
    const q = makeQueue()
    const ts = q.times[0]
    Object.assign(ts, { scheduleType: 'calendar_interval', localTime: '08:00:00' })
    const { mutations } = createMutations(q)
    mocks.updateTimeSet.mockResolvedValueOnce({ code: 200 }).mockResolvedValueOnce({ code: 500 })
    expect(await mutations.updateTimeSet(q, ts, { timeHHmm: '09:00' }, '', '', '')).toBe(true)
    expect(mocks.updateTimeSet.mock.lastCall?.[0].data.Info).toEqual({ local_time: '09:00:00' })
    expect(ts).toMatchObject({ enabled: false, time: '08:00', localTime: '09:00:00' })
    expect(await mutations.updateTimeSet(q, ts, { timeHHmm: '10:00' }, '', '', '')).toBe(false)
    expect(ts).toMatchObject({ enabled: false, time: '08:00', localTime: '09:00:00' })
  })

  it('同一行先失败后成功的连续乐观编辑保留成功值，且不回滚其他字段', async () => {
    const q = makeQueue()
    const { mutations } = createMutations(q)
    const ts = q.times[0]

    // 定时项：A 改 enabled 失败，B 改 days 成功
    const d1 = deferred<{ code: number; message?: string }>()
    const d2 = deferred<{ code: number; message?: string }>()
    mocks.updateTimeSet.mockReturnValueOnce(d1.promise).mockReturnValueOnce(d2.promise)
    const p1 = mutations.updateTimeSet(q, ts, { enabled: true }, 'enabled', 'off', 'on')
    const p2 = mutations.updateTimeSet(q, ts, { days: ['Monday'] }, 'days', 'Sun', 'Mon')
    d1.resolve({ code: 500, message: 'fail' })
    await p1
    d2.resolve({ code: 200 })
    await p2
    expect(ts.enabled).toBe(false)
    expect(ts.days).toEqual(['Monday'])

    // 定时项同字段：A 改 days 失败，B 改 days 成功
    const d3 = deferred<{ code: number; message?: string }>()
    const d4 = deferred<{ code: number; message?: string }>()
    mocks.updateTimeSet.mockReturnValueOnce(d3.promise).mockReturnValueOnce(d4.promise)
    const p3 = mutations.updateTimeSet(q, ts, { days: ['Tuesday'] }, 'days', 'Mon', 'Tue')
    const p4 = mutations.updateTimeSet(q, ts, { days: ['Wednesday'] }, 'days', 'Tue', 'Wed')
    d3.resolve({ code: 500, message: 'fail' })
    await p3
    d4.resolve({ code: 200 })
    await p4
    expect(ts.days).toEqual(['Wednesday'])

    // 步骤范围：A 失败后，B 仍使用最后确认的 expectedScriptId 's1'
    const row = q.items[0]
    const s1 = deferred<{ code: number; message?: string }>()
    const s2 = deferred<{ code: number; message?: string }>()
    mocks.updateItem.mockReturnValueOnce(s1.promise).mockReturnValueOnce(s2.promise)
    const ps1 = mutations.updateItemScope(q, row, { script: 's9', userIds: null }, 's', 's1', 's9')
    const ps2 = mutations.updateItemScope(
      q,
      row,
      { script: 's8', userIds: ['u1'] },
      's',
      's9',
      's8'
    )
    s1.resolve({ code: 500, message: 'fail' })
    await ps1
    s2.resolve({ code: 200 })
    await ps2
    expect(mocks.updateItem.mock.calls[1][0].expectedScriptId).toBe('s1')
    expect(row.script).toBe('s8')
    expect(row.userIds).toEqual(['u1'])
  })
})
