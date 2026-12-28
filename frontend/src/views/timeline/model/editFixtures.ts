/** 编辑用例共用的一套安排：今天是周三，现在 17:24。只给测试用。 */
import { DAY } from './clock'
import { everyDay } from './editBase'
import type { EditContext } from './editBase'
import { FILE_LANE, fileItemId } from './fileQueue'
import type {
  FileRole,
  TimelineItem,
  TimelineLoop,
  TimelinePlan,
  TimelineQueue,
  TimelineRun,
  TimelineSlot,
} from './types'

export const at = (hour: number, minute = 0): number => hour * 60 + minute
export const NOW = at(17, 24)

const NAMES: Record<string, string> = {
  a1: '方舟主号',
  a2: '方舟小号',
  gi: '原神',
  zz: '绝区零',
  ef: '终末地',
  bh: '崩坏三',
  bk: '网盘备份',
}

export function createContext(now = NOW): EditContext {
  let seq = 0
  return {
    now,
    newId: () => `new${++seq}`,
    nameOf: item => NAMES[item.scriptId ?? ''] ?? item.scriptId ?? item.file ?? '',
  }
}

export const slot = (minute: number, part: Partial<TimelineSlot> = {}): TimelineSlot => ({
  id: `s${minute}`,
  minute,
  days: everyDay(),
  once: null,
  enabled: true,
  ...part,
})

/** id 和托管 id 用同一个，读用例时好认 */
export const item = (id: string, lane: string, part: Partial<TimelineItem> = {}): TimelineItem => ({
  id,
  scriptId: id,
  file: null,
  role: null,
  lane,
  users: null,
  days: everyDay(),
  estimate: null,
  ...part,
})

export const queue = (
  id: string,
  items: TimelineItem[],
  part: Partial<TimelineQueue> = {}
): TimelineQueue => ({
  id,
  name: NAMES[items[0]?.scriptId ?? ''] ?? items[0]?.id ?? id,
  paused: false,
  slots: [],
  startup: 'Never',
  loop: null,
  follow: null,
  power: null,
  powerDelay: 1,
  items,
  ...part,
})

export const loop = (every: number, part: Partial<TimelineLoop> = {}): TimelineLoop => ({
  every,
  anchor: 'start',
  next: null,
  ...part,
})

/** 脚本文件，编号由队列定 */
export const file = (queueId: string, role: FileRole): TimelineItem =>
  item(fileItemId(queueId, role), FILE_LANE, { scriptId: null, file: `${role}.bat`, role })

export function createPlan(): TimelinePlan {
  return {
    lanes: [
      { id: 'main', kind: 'desktop', name: 'Windows 前台' },
      { id: 'emu:1', kind: 'emulator', name: '模拟器 1' },
      { id: 'emu:2', kind: 'emulator', name: '模拟器 2' },
      { id: 'user:guaji', kind: 'session', name: 'guaji 会话' },
      { id: 'bg1', kind: 'background', name: '后台' },
    ],
    queues: [
      queue('daily', [item('a1', 'emu:1'), item('a2', 'emu:1')], {
        name: '早晚日常',
        slots: [slot(at(5)), slot(at(17))],
      }),
      queue('ba', [item('ba', 'emu:1')], { loop: loop(120) }),
      queue('al', [item('al', 'emu:2')], { startup: 'Always' }),
      queue('gi', [item('gi', 'main')], { slots: [slot(at(19))] }),
      queue('zz', [item('zz', 'main')], { slots: [slot(at(19, 30))] }),
      queue('ef', [item('ef', 'main')], { slots: [slot(at(20, 45))], power: 'Reboot' }),
      queue('bk', [item('bk', 'bg1')], { slots: [slot(at(20, 40))] }),
    ],
  }
}

/** 新建的 id 换成托管名，一条队列写成一行好比较：「原神+绝区零 19:00 ~120 →Reboot」 */
export function show(plan: TimelinePlan, lane?: string): string[] {
  const clock = (minute: number) =>
    `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`
  return plan.queues
    .filter(one => lane === undefined || one.items.some(old => old.lane === lane))
    .map(one => {
      const items = one.items.map((old, i) => {
        const other = old.lane === one.items[0]?.lane ? '' : `@${old.lane}`
        return `${i ? '+' : ''}${old.scriptId ?? old.file}${other}`
      })
      const slots = one.slots.map(old => clock(old.minute))
      return [
        items.join(''),
        slots.join('/'),
        one.startup !== 'Never' && one.startup,
        one.loop && `~${one.loop.every}${one.loop.anchor === 'finish' ? '跑完' : ''}`,
        one.follow && `接${one.follow.queueId}隔${one.follow.minutes}`,
        one.power && `→${one.power}`,
        one.paused && '停用',
      ]
        .filter(Boolean)
        .join(' ')
    })
}

/** 推算出来的一段 */
export const run = (
  itemId: string,
  start: number,
  end: number,
  part: Partial<TimelineRun> = {}
): TimelineRun => ({
  key: `${itemId}@${start}`,
  round: `${part.queueId ?? itemId}@${part.occurrence ?? start}`,
  taskId: null,
  waitingId: null,
  recordId: null,
  recorded: false,
  queueId: itemId,
  itemId,
  scriptId: itemId,
  file: null,
  power: null,
  lane: 'main',
  users: [],
  trigger: 'timed',
  slotId: null,
  occurrence: start,
  index: 0,
  count: 1,
  due: start,
  start,
  end,
  estimate: end - start,
  state: 'plan',
  blockedBy: null,
  loopFrom: null,
  followFrom: null,
  ...part,
})

export const TOMORROW = DAY
