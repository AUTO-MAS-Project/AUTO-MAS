import { describe, expect, it } from 'vite-plus/test'
import type { TaskScopeDraft } from '@/composables/taskSelection'
import type { SchedulerStatus, SchedulerTab } from './schedulerConstants'
import { findReusableSchedulerTab, isDefaultScopeDraft } from './schedulerTabReuse'

const tab = (
  key: string,
  selectedTaskId: string | null,
  options: Partial<SchedulerTab> & { status?: SchedulerStatus } = {}
): SchedulerTab => ({
  key,
  title: key,
  closable: key !== 'main',
  selectedTaskId,
  selectedMode: null,
  taskId: null,
  automatic: false,
  ...options,
})

const statusFor = (map: Record<string, SchedulerStatus>) => (item: SchedulerTab) =>
  map[item.key] ?? '结束'

const defaultScope = (): TaskScopeDraft => ({
  uid: 'q1',
  kind: 'queue',
  selection: 'all',
  params: {},
  entries: [
    {
      uid: 'item-1',
      scriptId: 'script-1',
      name: 'script',
      selection: 'all',
      selected: [],
      params: {},
      users: [{ uid: 'u1', name: 'user', enabled: true, remainedDay: -1 }],
    },
  ],
})

describe('findReusableSchedulerTab', () => {
  it('复用同目标且已结束的自动标签', () => {
    const tabs = [
      tab('main', null),
      tab('tab-2', 'q1', { taskId: 'run-1', automatic: true }),
      tab('tab-3', 'q2', { taskId: 'run-2', automatic: true }),
    ]
    expect(
      findReusableSchedulerTab(tabs, 'q2', { statusFor: statusFor({ 'tab-3': '结束' }) })?.key
    ).toBe('tab-3')
  })

  it('空闲与异常结束的自动标签也可以复用', () => {
    const idle = tab('tab-2', 'q1', { automatic: true })
    expect(findReusableSchedulerTab([idle], 'q1', { statusFor: () => '空闲' })?.key).toBe('tab-2')
    const failed = tab('tab-3', 'q1', { taskId: 'run-1', automatic: true })
    expect(findReusableSchedulerTab([failed], 'q1', { statusFor: () => '异常' })?.key).toBe('tab-3')
  })

  it('不复用正在运行、有任务未结束的标签', () => {
    const running = tab('tab-2', 'q1', { taskId: 'run-1', automatic: true })
    expect(findReusableSchedulerTab([running], 'q1', { statusFor: () => '运行' })).toBeUndefined()
    const created = tab('tab-2', 'q1', { taskId: 'run-1', automatic: true })
    expect(findReusableSchedulerTab([created], 'q1', { statusFor: () => '运行' })).toBeUndefined()
  })

  it('不复用主调度台', () => {
    const main = tab('main', 'q1', { taskId: 'run-1', automatic: true })
    expect(findReusableSchedulerTab([main], 'q1', { statusFor: () => '结束' })).toBeUndefined()
  })

  it('不复用没有运行记录的手动空白台或已编辑草稿标签', () => {
    const blank = tab('tab-2', 'q1', { taskId: null, automatic: false })
    expect(findReusableSchedulerTab([blank], 'q1', { statusFor: () => '空闲' })).toBeUndefined()
    const edited = tab('tab-3', 'q1', {
      taskId: 'run-1',
      automatic: true,
      scope: { ...defaultScope(), selection: 'explicit' },
    })
    expect(findReusableSchedulerTab([edited], 'q1', { statusFor: () => '结束' })).toBeUndefined()
    const params = tab('tab-4', 'q1', {
      taskId: 'run-1',
      automatic: true,
      scope: { ...defaultScope(), params: { custom: 1 } },
    })
    expect(findReusableSchedulerTab([params], 'q1', { statusFor: () => '结束' })).toBeUndefined()
  })

  it('选的目标不同或没有目标时不复用', () => {
    const tabs = [tab('tab-2', 'q1', { automatic: true }), tab('tab-3', null, { automatic: true })]
    expect(findReusableSchedulerTab(tabs, 'q2', { statusFor: () => '结束' })).toBeUndefined()
    expect(findReusableSchedulerTab(tabs, undefined, { statusFor: () => '结束' })).toBeUndefined()
    expect(findReusableSchedulerTab(tabs, null, { statusFor: () => '结束' })).toBeUndefined()
  })

  it('跳过手动启动还没返回的调度台', () => {
    const tabs = [tab('tab-2', 'q1', { automatic: true }), tab('tab-3', 'q1', { automatic: true })]
    expect(
      findReusableSchedulerTab(tabs, 'q1', {
        statusFor: () => '空闲',
        startingKeys: new Set(['tab-2']),
      })?.key
    ).toBe('tab-3')
    expect(
      findReusableSchedulerTab(tabs, 'q1', {
        statusFor: () => '空闲',
        startingKeys: new Set(['tab-2', 'tab-3']),
      })
    ).toBeUndefined()
    const startingTab = tab('tab-4', 'q1', { automatic: true, starting: true })
    expect(
      findReusableSchedulerTab([startingTab], 'q1', { statusFor: () => '空闲' })
    ).toBeUndefined()
  })

  it('有多个可复用时取最早的那个', () => {
    const tabs = [tab('tab-2', 'q1', { automatic: true }), tab('tab-5', 'q1', { automatic: true })]
    expect(findReusableSchedulerTab(tabs, 'q1', { statusFor: () => '结束' })?.key).toBe('tab-2')
  })

  it('默认范围草稿允许复用，用户覆盖任一账号参数则视为草稿', () => {
    const scope = defaultScope()
    expect(isDefaultScopeDraft(scope)).toBe(true)
    expect(isDefaultScopeDraft(undefined)).toBe(true)
    scope.entries[0].params = { custom: 'x' }
    expect(isDefaultScopeDraft(scope)).toBe(false)
    const userParams = defaultScope()
    userParams.entries[0].users[0].params = { custom: 'x' }
    expect(isDefaultScopeDraft(userParams)).toBe(false)
  })
})
