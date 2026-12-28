import { createClock } from './clock'
import { FakeQueueBackend } from './fakeQueueBackend'
import { FILE_LANE, fileItemId } from './fileQueue'
import { planChanges } from './queueChanges'
import { planFromQueues } from './queues'
import type { FileRole, TimelineItem, TimelinePlan, TimelineQueue, TimelineScript } from './types'

/** 写回和撤销两份用例共用的队列、计划。 */
const clock = createClock(new Date(2026, 11, 23))
const NOW = 10 * 60
export const ALL = Array<boolean>(7).fill(true)

const script = (id: string, lane: string | null): TimelineScript => ({
  id,
  name: id,
  type: 'General',
  users: [],
  lane,
  lanes: lane === 'main' ? ['main', 'desktop', 'user:7'] : lane ? [lane] : [],
  takesTurns: false,
  estimate: null,
})

export const time = (text: string, more = {}) => ({
  uid: null,
  Info: { Time: `2000-01-01T${text.padEnd(8, ':00')}+08:00`, ...more },
})
export const item = (ScriptId: string, more = {}) => ({
  uid: null,
  Info: { ScriptId, ...more },
  Schedule: {},
})

/** 每条用例前由 seedBackend 换新的 */
export let backend: FakeQueueBackend

export const readPlan = () => planFromQueues({ ...backend.read(), lanes: [], clock }).plan
export const diff = (after: TimelinePlan, before = readPlan(), now = NOW) =>
  planChanges(before, after, backend.source, clock, now)
export const edit = (change: (plan: TimelinePlan) => void) => {
  const plan = structuredClone(readPlan())
  change(plan)
  return plan
}
export const find = (plan: TimelinePlan, id: string) => plan.queues.find(queue => queue.id === id)!

export const newItem = (
  scriptId: string,
  lane: string,
  more: Partial<TimelineItem> = {}
): TimelineItem => ({
  id: `new-${scriptId}`,
  scriptId,
  file: null,
  role: null,
  lane,
  users: null,
  days: [...ALL],
  estimate: null,
  ...more,
})
export const newFile = (
  queueId: string,
  file: string,
  role: FileRole = 'before'
): TimelineItem => ({
  ...newItem('', FILE_LANE, { scriptId: null, file, role }),
  id: fileItemId(queueId, role),
})
export const newQueue = (id: string, items: TimelineItem[]): TimelineQueue => ({
  id,
  name: id,
  paused: false,
  slots: [{ id: `${id}-s`, minute: 1140, days: [...ALL], once: null, enabled: true }],
  startup: 'Never',
  loop: null,
  follow: null,
  power: null,
  powerDelay: 1,
  items,
})

export function seedBackend(): void {
  backend = new FakeQueueBackend([
    script('maa', 'emu:e1'),
    script('hsr', 'main'),
    script('m9a', 'emu:e2'),
    script('nodevice', null),
  ])
  backend.add('A', {
    Info: {
      Name: '早班',
      TimeEnabled: true,
      IfScriptBeforeTask: true,
      ScriptBeforeTask: 'D:\\pre.bat',
    },
    TimeSet: [time('07:30:20', { Days: ['Monday', 'Friday'] }), time('19:00')],
    QueueItem: [
      item('nodevice'),
      item('maa', { UserIds: ['u1'] }),
      item('hsr', { ExecutionSession: 'main', ExpectedMinutes: 5 }),
    ],
  })
  backend.add('B', {
    Info: { Name: '循环', CycleEnabled: true, StartUpMode: 'DailyFirst' },
    Cycle: { IntervalMinutes: 120, NextRunAtOverride: '2026-12-23T15:20:30+08:00' },
    // 总开关关着，留下的这条不能因为别的编辑跑起来
    TimeSet: [time('03:00')],
    QueueItem: [item('m9a'), item('-')],
  })
  backend.add('文件', {
    Info: {
      Name: '备份',
      TimeEnabled: true,
      IfScriptBeforeTask: true,
      ScriptBeforeTask: 'D:\\backup.ps1',
    },
    TimeSet: [time('02:00')],
  })
  backend.add('手动', { Info: { Name: '手动' }, QueueItem: [item('maa')] })
}
