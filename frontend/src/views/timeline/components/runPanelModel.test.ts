import { describe, expect, it } from 'vite-plus/test'
import type { LiveTask, TimelineQueue, TimelineRun, TimelineScript } from '../model/types'
import {
  accountRows,
  busyTabs,
  idleNote,
  lineAt,
  logRun,
  pickFacts,
  roundOf,
  runFacts,
  stateTag,
  togglePick,
  waitReason,
  type PanelWords,
} from './runPanelModel'
import { estimateFor } from '../model/runRules'

const NOW = 17 * 60 + 24

const words: PanelWords = {
  time: minute => `${Math.floor(minute / 60)}:${String(Math.floor(minute % 60)).padStart(2, '0')}`,
  when: minute => `D${Math.floor(minute / 1440)} ${Math.floor(minute % 1440)}`,
  length: minutes => `${Math.round(minutes)}m`,
  lane: id => id,
  target: ({ scriptId, file }) => file ?? scriptId ?? '',
  power: signal => signal,
}

const script: TimelineScript = {
  id: 's1',
  name: '示例托管',
  type: 'MAA',
  users: [
    { id: 'u1', name: '账号甲', enabled: true },
    { id: 'u2', name: '账号乙', enabled: false },
    { id: 'u3', name: '账号丙', enabled: true },
  ],
  lane: 'emu:1',
  lanes: ['emu:1'],
  takesTurns: false,
  estimate: 40,
}

const run = (more: Partial<TimelineRun> = {}): TimelineRun => ({
  key: 'r1',
  round: 'r1',
  waitingId: null,
  taskId: null,
  recordId: null,
  recorded: false,
  queueId: 'q1',
  itemId: 'i1',
  scriptId: 's1',
  file: null,
  power: null,
  lane: 'emu:1',
  users: ['u1', 'u3'],
  trigger: 'timed',
  slotId: null,
  occurrence: 1140,
  index: 0,
  count: 1,
  due: 1140,
  start: 1140,
  end: 1180,
  estimate: 40,
  state: 'plan',
  blockedBy: null,
  loopFrom: null,
  followFrom: null,
  ...more,
})

const queue = (more: Partial<TimelineQueue> = {}): TimelineQueue => ({
  id: 'q1',
  name: '示例队列',
  paused: false,
  slots: [],
  startup: 'Never',
  loop: null,
  follow: null,
  power: null,
  powerDelay: 1,
  items: [],
  ...more,
})

const labels = (facts: { label: { key: string }; value: unknown }[]) =>
  facts.map(entry => entry.label.key.split('.').at(-1))

describe('挑账号', () => {
  it('没启用的不算在全部里，全勾上存成 null', () => {
    const one = togglePick(null, 'u1', script)
    expect(one).toEqual(['u3'])
    expect(togglePick(one, 'u3', script)).toEqual([])
    expect(togglePick(one, 'u1', script)).toBeNull()
    expect(estimateFor(script, one)).toBe(20)
    expect(estimateFor(script, null)).toBe(40)
  })

  it('没选模拟器、没跑过、一个都没勾的，各自写明', () => {
    const values = (target: TimelineScript, picks: string[] | null) =>
      pickFacts(target, picks, null, words).map(entry => entry.value)
    expect(values({ ...script, lane: null, estimate: null }, null)).toEqual([
      { key: 'core.timeline.panel.noDevice', named: undefined },
      { key: 'core.timeline.panel.neverRan', named: undefined },
    ])
    expect(values(script, [])).toEqual(['emu:1', '—'])
  })
})

describe('在跑的任务', () => {
  it('一条一个页签，写跑到第几项，等着执行的关机也算一个', () => {
    const runs = [
      run({ key: 'a', taskId: 't1', count: 2, state: 'done' }),
      run({ key: 'b', taskId: 't1', count: 2, index: 1, state: 'running', scriptId: 's2' }),
      run({ key: 'p', power: 'Sleep', queueId: null, itemId: null, state: 'waiting' }),
    ]
    const live = {
      taskId: 't1',
      name: '示例队列',
      // 夹着脚本文件的，前面那一段已经跑完一块
      offset: 1,
      count: 3,
      items: [{ state: 'done' }, { state: 'running' }],
    } as LiveTask
    const tabs = busyTabs([live], runs, runs[0])
    expect(tabs.map(tab => [tab.run.key, tab.queueName, tab.step, tab.on])).toEqual([
      ['b', '示例队列', '3/3', true],
      ['p', '', '', false],
    ])
  })

  it('同一轮连着完成后的动作一起列，别的轮次不混进来', () => {
    const runs = [
      run({ key: 'p', itemId: null, power: 'Reboot', index: 2 }),
      run({ key: 'b', itemId: 'i2', index: 1 }),
      run({ key: 'a' }),
      run({ key: 'next', round: 'r2' }),
      // 同一刻循环也到点，另外受理了一轮
      run({ key: 'cycle', round: 'r3', trigger: 'cycle' }),
    ]
    expect(roundOf(runs[2], runs).map(entry => entry.key)).toEqual(['a', 'b', 'p'])
  })

  const rowsOf = (target: TimelineRun) =>
    accountRows(target, script, 1150).map(row => [
      row.name,
      row.tag?.text.key.split('.').at(-1),
      row.minutes,
    ])

  it('在跑的写用了多久；停下以后，没轮到的写没跑，跑到一半的写已停止', () => {
    const accounts = [
      { id: 'u1', name: '甲', status: '完成', start: 1140, end: 1147 },
      { id: 'u2', name: '乙', status: '运行', start: 1147, end: null },
      { id: 'u3', name: '丙', status: '等待', start: null, end: null },
    ]
    expect(rowsOf(run({ taskId: 't1', state: 'running', accounts }))).toEqual([
      ['甲', 'done', 7],
      ['乙', 'running', 3],
      ['丙', 'pending', null],
    ])
    expect(rowsOf(run({ taskId: 't1', state: 'stopped', end: 1149, accounts }))).toEqual([
      ['甲', 'done', 7],
      ['乙', 'stopped', 2],
      ['丙', 'notRun', null],
    ])
  })

  it('跑过的看记录：谁出错写得出来，删掉的账号还有名字；手动停的不写异常', () => {
    const accounts = [
      { id: 'u1', name: '甲', status: '完成', start: 1140, end: 1147 },
      { id: 'gone', name: '乙', status: '异常', start: 1147, end: 1149 },
      { id: 'u3', name: '丙', status: '等待', start: null, end: null },
    ]
    expect(rowsOf(run({ state: 'failed', accounts }))).toEqual([
      ['甲', 'done', 7],
      ['乙', 'failed', 2],
      ['丙', 'notRun', null],
    ])
    expect(rowsOf(run({ state: 'stopped', accounts }))[1]).toEqual(['乙', 'stopped', 2])
  })

  it('还没开跑的只列名字，写等待', () => {
    expect(rowsOf(run())).toEqual([
      ['账号甲', 'pending', null],
      ['账号丙', 'pending', null],
    ])
  })
})

describe('写在账号下面的几行', () => {
  const more = { now: NOW, queue: queue(), follow: null, runs: [], estimated: true }
  const facts = (target: TimelineRun) => labels(runFacts(target, more, words))

  it('准点开始的不把同一个时间写两遍，被挡着的写预计几点开始', () => {
    expect(facts(run())).toEqual(['lane', 'trigger', 'endAt'])
    expect(facts(run({ start: 1185, end: 1225 }))).toEqual(['lane', 'trigger', 'startAt', 'endAt'])
  })

  it('跑完的写起止', () => {
    expect(facts(run({ state: 'done', start: 1141 }))).toEqual([
      'lane',
      'trigger',
      'started',
      'ended',
    ])
  })
})

it('接着别人跑的，触发写接在谁后面、隔几分钟；手动点的照旧写手动', () => {
  const follow = { name: 'one', minutes: 10 }
  const trigger = (target: TimelineRun) =>
    runFacts(target, { now: NOW, queue: queue(), follow, runs: [], estimated: true }, words)[1]
      .value
  expect(trigger(run({ trigger: 'cycle' }))).toEqual({
    key: 'core.timeline.panel.trigger.follow',
    named: follow,
  })
  expect(trigger(run({ trigger: 'manual' }))).toMatchObject({
    key: 'core.timeline.panel.trigger.manual',
  })
  // 排过队的写原定几点，不写真受理的那一刻
  expect(trigger(run({ planned: 1130 }))).toMatchObject({ named: { time: words.time(1130) } })
})

describe('状态和等待原因', () => {
  it('今天的写计划几点，别的日子写哪天', () => {
    expect(stateTag(run(), NOW, words).text).toEqual({
      key: 'core.timeline.panel.state.plan',
      named: { time: '19:00' },
    })
    const tomorrow = run({ start: 1140 + 1440, due: 1140 + 1440 })
    expect(stateTag(tomorrow, NOW, words).text.key).toBe('core.timeline.panel.state.at')
  })

  it('分清被谁占着：别的托管、脚本文件，在别的行上的写明是哪一行', () => {
    const why = (more: Partial<TimelineRun>) =>
      waitReason(run(more), words)?.key.split('.').at(-1) ?? null
    const waiting = { state: 'waiting' as const, taskId: 't1' }
    expect(why({})).toBeNull()
    expect(why({ state: 'failed', interrupted: true })).toBe('interrupted')
    expect(why({ blockedBy: { scriptId: 's2', file: null, lane: 'emu:1' } })).toBe('willWait')
    expect(why({ ...waiting, blockedBy: { scriptId: 's2', file: null, lane: 'emu:1' } })).toBe(
      'waitingAt'
    )
    const byFile = { scriptId: null, file: 'a.bat', lane: 'bg:1' }
    const second = run({ ...waiting, scriptId: null, file: 'b.bat', blockedBy: byFile })
    expect(waitReason({ ...second, lane: 'bg:1' }, words)).toMatchObject({
      key: 'core.timeline.panel.why.waitingAt',
      named: { name: 'a.bat' },
    })
    const far = { ...waiting, blockedBy: { scriptId: 's2', file: null, lane: 'emu:2' } }
    expect(waitReason(run(far), words)).toMatchObject({
      key: 'core.timeline.panel.why.elsewhereAt',
      named: { name: 's2', lane: 'emu:2' },
    })
    expect(why({ ...far, start: null })).toBe('elsewhere')
  })

  it('排着时间、只是被关机压住的，写等开机', () => {
    const slot = { id: 't', minute: 480, days: Array(7).fill(true), once: null, enabled: true }
    const note = (target: TimelineQueue, waitBoot: boolean) =>
      idleNote(target, waitBoot).key.split('.').at(-1)
    expect(note(queue({ slots: [slot] }), true)).toBe('waitBoot')
    expect(note(queue(), true)).toBe('loose')
    expect(note(queue({ slots: [slot] }), false)).toBe('none')
    expect(note(queue({ slots: [slot], paused: true }), true)).toBe('paused')
  })
})

it('还没跑的、在排队的看它上次的日志，先找同一块，再找同一个托管', () => {
  const same = run({ key: 'same', state: 'done', taskId: 't1' })
  const other = run({ key: 'other', state: 'done', taskId: 't2', itemId: 'i9', start: 1150 })
  const runs = [same, other]
  expect(logRun(run(), { itemId: 'i1', scriptId: 's1' }, runs)?.key).toBe('same')
  const queued = run({ state: 'waiting', waitingId: 'w' })
  expect(logRun(queued, { itemId: 'i1', scriptId: 's1' }, runs)?.key).toBe('same')
  expect(logRun(null, { itemId: null, scriptId: 's1' }, runs)?.key).toBe('other')
  expect(logRun(other, { itemId: 'i9', scriptId: 's1' }, runs)?.key).toBe('other')
})

describe('点在哪一刻，日志翻到哪一行', () => {
  const log = [
    '[2026-12-23 23:58:10] 开始',
    '没写时刻的一行，用时 00:00:09.5 之后',
    '23:59:30 第一步',
    '[2026-12-24 00:01:00.120][INF] 第二步',
  ].join('\n')
  const start = 23 * 60 + 58

  it('停在那一刻之前写下的最后一行，跨零点也对', () => {
    expect(lineAt(log, start, start + 0.5)).toBe(1)
    expect(lineAt(log, start, start + 1.9)).toBe(3)
    expect(lineAt(log, start, start + 5)).toBe(4)
  })

  it('没有时刻的日志从头看', () => {
    expect(lineAt('开始\n用时 0:01:30\n完成', start, start + 3)).toBe(1)
  })
})
