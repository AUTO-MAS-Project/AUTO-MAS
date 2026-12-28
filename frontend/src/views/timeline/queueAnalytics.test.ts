import { beforeEach, expect, it, vi } from 'vite-plus/test'
import type { QueueWrite } from './model/queueFields'

const recorded = vi.hoisted(() => [] as unknown[][])
vi.mock('@/utils/analytics', () => ({
  analyticsCountBucket: String,
  beginAnalyticsOperation: (name: string) => ({
    finish: (props: object) => recorded.push([name, props]),
  }),
}))
const { observeStart, observeWrites } = await import('./queueAnalytics')

const source = {
  index: [],
  scripts: [],
  data: {
    q: {
      Info: { CycleEnabled: true },
      TimeSet: { order: [{ uid: 's1' }, { uid: 's2' }], data: {} },
      QueueItem: { order: [{ uid: 'i1' }], data: {} },
    },
  },
}
const writes: QueueWrite[] = [
  { op: 'create', ref: 'n', queue: { Info: { Name: '早班' } } },
  {
    op: 'update',
    queueId: 'q',
    queue: {
      Info: { TimeEnabled: false },
      TimeSet: [
        { uid: 's1', Info: { Time: '2000-01-01T08:00:00+08:00' } },
        { uid: null, Info: {} },
      ],
      QueueItem: [{ uid: 'i1', Info: {}, Schedule: { Days: ['Monday'] } }],
    },
  },
]

beforeEach(() => void (recorded.length = 0))

it('一次写回按旧页面的口径分开记，不带名字和时刻', async () => {
  await observeWrites(writes, source, async () => null)
  const count = (count_bucket: string) => ({ count_bucket, outcome: 'success' })
  expect(recorded).toEqual([
    ['queue_manage_finished', { action: 'create', queue_kind: 'normal', ...count('1') }],
    [
      'queue_schedule_changed',
      { schedule_kind: 'queue_time', action: 'disable', outcome: 'success' },
    ],
    ['queue_time_set_changed', { action: 'create', ...count('1') }],
    ['queue_time_set_changed', { action: 'delete', ...count('1') }],
    ['queue_time_set_changed', { action: 'update', ...count('1') }],
    ['queue_schedule_changed', { schedule_kind: 'queue_time', action: 'days', outcome: 'success' }],
  ])
})

it('没写成记失败，错误照样往外抛', async () => {
  const failing = observeWrites(writes, source, () => Promise.reject(new Error('不收')))
  await expect(failing).rejects.toThrow('不收')
  expect(recorded.every(([, props]) => (props as { outcome: string }).outcome === 'failure')).toBe(
    true
  )
})

it('点开始照调度中心的口径记：排着的也算受理了，只跑一部分的另记一条', async () => {
  const script = { '0': { uid: '-', children: { '0': { uid: 'a' } } } }
  await observeStart(script, async () => null)
  const shared = { source: 'scheduler', mode: 'AutoProxy' }
  expect(recorded).toEqual([
    ['task_start_result', { ...shared, target_kind: 'script', outcome: 'accepted' }],
  ])
  recorded.length = 0
  const rest = { '0': { uid: 'q', children: { '0': { uid: 'i1' } } } }
  await expect(observeStart(rest, () => Promise.reject(new Error('不收')))).rejects.toThrow()
  expect(recorded).toMatchObject([
    ['task_resume_requested', { scope_kind: 'queue_users', request_outcome: 'failure' }],
    ['task_start_result', { target_kind: 'queue', outcome: 'failure' }],
  ])
})
